"""Parameterized local HTTP chunk receiver, heartbeat/stall tracker, and async remux coordinator."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import config_loader
import finish_video


def _disk_free_gb(path: str | None) -> float:
    if not path:
        return -1.0
    try:
        p = Path(os.path.abspath(path))
        while not p.exists() and p.parent != p:
            p = p.parent
        return round(shutil.disk_usage(str(p)).free / (1024**3), 2)
    except OSError:
        return -1.0


class CaptureServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 18765,
        allowed_roots: list[str] | None = None,
        progress_path: str | None = None,
        finalize_fn: Callable[..., dict[str, Any]] | None = None,
        max_retries: int = 2,
        cors_origins: list[str] | None = None,
        forbidden_path_segments: list[str] | None = None,
        primary_root: str = "./output",
        overflow_root: str | None = None,
        video_subdir: str = "",
        primary_reserve_gb: float = 3.0,
        ffmpeg_path: str | None = None,
        staging_dir: str | None = None,
    ):
        self.progress_path = os.path.abspath(progress_path) if progress_path else None
        self.primary_root = os.path.abspath(primary_root)
        self.overflow_root = os.path.abspath(overflow_root) if overflow_root else None
        self.staging_dir = os.path.abspath(staging_dir) if staging_dir else None
        self.video_subdir = video_subdir
        self.primary_reserve_gb = float(primary_reserve_gb)
        self.ffmpeg_path = ffmpeg_path

        roots = list(allowed_roots or [])
        if not roots:
            if self.staging_dir:
                roots = [self.staging_dir]
            elif self.progress_path:
                roots = [os.path.dirname(self.progress_path)]
            else:
                roots = [os.getcwd()]
        self.allowed_roots = [os.path.realpath(os.path.abspath(r)) for r in roots]

        self.forbidden_segments = {seg.strip().casefold() for seg in (forbidden_path_segments or []) if seg.strip()}
        self.cors_origins = {o.strip() for o in (cors_origins or []) if o.strip()}
        self.max_retries = int(max_retries)
        self.finalize_fn = finalize_fn or self._default_finalize

        self.state_lock = threading.Lock()
        self.slots: dict[int, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.next_event_id = 1
        self.acked_event_id = 0
        super().__init__((host, port), _Handler)

    def _default_finalize(
        self,
        staging_path: str,
        lesson: dict[str, Any],
        recorded_width: int,
        recorded_height: int,
        heartbeat_monotonic: bool = True,
        recorded_duration: float | None = None,
    ) -> dict[str, Any]:
        return finish_video.finalize_lesson(
            staging_path,
            lesson,
            recorded_width=recorded_width,
            recorded_height=recorded_height,
            primary_root=self.primary_root,
            overflow_root=self.overflow_root,
            video_subdir=self.video_subdir,
            min_free_gb=self.primary_reserve_gb,
            heartbeat_monotonic=heartbeat_monotonic,
            recorded_duration=recorded_duration,
            ffmpeg_bin=self.ffmpeg_path,
            forbidden_path_segments=self.forbidden_segments,
        )

    def safe_path(self, raw_path: str) -> str | None:
        if not raw_path:
            return None
        ap = os.path.realpath(os.path.abspath(raw_path))
        if self.forbidden_segments:
            parts_cf = {p.casefold() for p in Path(ap).parts}
            if parts_cf & self.forbidden_segments:
                return None
        ap_cf = os.path.normcase(ap)
        for root in self.allowed_roots:
            r_cf = os.path.normcase(root)
            r_prefix = r_cf.rstrip(os.sep) + os.sep
            if ap_cf == r_cf or ap_cf.startswith(r_prefix):
                return ap
        return None

    def _load_progress_locked(self) -> dict[str, Any] | None:
        if not self.progress_path or not os.path.exists(self.progress_path):
            return None
        return json.loads(Path(self.progress_path).read_text(encoding="utf-8"))

    def _save_progress_locked(self, data: dict[str, Any]) -> None:
        if not self.progress_path:
            return
        p = Path(self.progress_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    def _push_event_locked(self, ev_type: str, slot: int, lesson_key: str, result: dict[str, Any]) -> dict[str, Any]:
        ev = {
            "id": self.next_event_id,
            "type": ev_type,
            "slot": slot,
            "lesson_key": lesson_key,
            "ts": time.time(),
            "result": result,
        }
        self.next_event_id += 1
        self.events.append(ev)
        return ev

    def _mark_lesson_failed_locked(self, lesson_key: str, error_msg: str) -> None:
        prog = self._load_progress_locked()
        if prog and lesson_key in prog.get("lessons", {}):
            entry = prog["lessons"][lesson_key]
            entry["retries"] = int(entry.get("retries", 0)) + 1
            entry["status"] = "retry_pending" if entry["retries"] <= self.max_retries else "failed"
            entry["error"] = error_msg
            self._save_progress_locked(prog)

    def assign_slot(self, slot: int, lesson_key: str, staging_path: str) -> dict[str, Any]:
        now = time.time()
        with self.state_lock:
            entry: dict[str, Any] = {
                "slot": slot,
                "lesson_key": lesson_key,
                "staging_path": staging_path,
                "state": "assigned",
                "assigned_at": now,
                "last_heartbeat_at": now,
                "finalizing_at": None,
                "cur": 0.0,
                "dur": 0.0,
                "bytes_sent": 0,
                "last_cur_advance_at": now,
                "total_video_frames": 0,
                "last_frames_advance_at": now,
                "dropped_frames": 0,
                "video_width": 0,
                "video_height": 0,
                "auth_ok": True,
                "resized": False,
                "error": None,
                "heartbeat_monotonic": True,
            }
            self.slots[slot] = entry
            prog = self._load_progress_locked()
            if prog and lesson_key in prog.get("lessons", {}):
                prog["lessons"][lesson_key]["status"] = "running"
                self._save_progress_locked(prog)
            return dict(entry)

    def release_slot(self, slot: int, mark_retry: bool = False, error: str | None = None) -> dict[str, Any]:
        with self.state_lock:
            s = self.slots.get(slot)
            lesson_key = s.get("lesson_key") if s else None
            if s:
                s["state"] = "idle"
                s["error"] = None
                s["auth_ok"] = True
                s["finalizing_at"] = None
            if mark_retry and lesson_key:
                self._mark_lesson_failed_locked(lesson_key, error or "slot released after error/stall")
            return {"ok": True, "slot": slot, "lesson_key": lesson_key}

    def record_heartbeat(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        slot = int(payload["slot"])
        incoming_key = str(payload.get("lesson_key", ""))
        with self.state_lock:
            s = self.slots.get(slot)
            if s is not None:
                cur_state = s.get("state")
                if s.get("lesson_key") != incoming_key:
                    if cur_state in ("assigned", "recording", "finalizing"):
                        return {"ignored": True, "reason": "stale_lesson", "slot": dict(s)}
                    s = None
                elif cur_state in ("finalizing", "idle"):
                    return {"ignored": True, "reason": "slot_not_recording", "slot": dict(s)}

            if s is None:
                s = {
                    "slot": slot,
                    "lesson_key": incoming_key,
                    "staging_path": payload.get("staging_path", ""),
                    "state": "recording",
                    "assigned_at": now,
                    "last_heartbeat_at": now,
                    "finalizing_at": None,
                    "cur": 0.0,
                    "dur": 0.0,
                    "bytes_sent": 0,
                    "last_cur_advance_at": now,
                    "total_video_frames": 0,
                    "last_frames_advance_at": now,
                    "dropped_frames": 0,
                    "video_width": 0,
                    "video_height": 0,
                    "auth_ok": True,
                    "resized": False,
                    "error": None,
                    "heartbeat_monotonic": True,
                }
                self.slots[slot] = s

            prev_cur = float(s.get("cur", 0.0))
            prev_frames = int(s.get("total_video_frames", 0))
            first_hb = s.get("state") == "assigned"

            cur = float(payload.get("cur", prev_cur))
            dur = float(payload.get("dur", s.get("dur", 0.0)))
            frames = int(payload.get("totalVideoFrames", prev_frames))

            if first_hb or cur >= prev_cur + 0.5:
                s["last_cur_advance_at"] = now
            if first_hb or frames > prev_frames:
                s["last_frames_advance_at"] = now
            elif prev_frames > 0 and frames < prev_frames:
                s["heartbeat_monotonic"] = False
            elif (now - s["last_frames_advance_at"]) > 60.0 and cur > prev_cur + 2.0:
                s["heartbeat_monotonic"] = False

            s["state"] = "recording"
            s["last_heartbeat_at"] = now
            s["cur"] = cur
            s["dur"] = dur
            s["bytes_sent"] = int(payload.get("bytesSent", s.get("bytes_sent", 0)))
            s["total_video_frames"] = frames
            s["dropped_frames"] = int(payload.get("droppedFrames", s.get("dropped_frames", 0)))
            if payload.get("videoWidth"):
                s["video_width"] = int(payload["videoWidth"])
            if payload.get("videoHeight"):
                s["video_height"] = int(payload["videoHeight"])
            if "authOk" in payload:
                s["auth_ok"] = bool(payload["authOk"])
            if payload.get("resized"):
                s["resized"] = True
            if payload.get("error"):
                s["error"] = str(payload["error"])
            return {"ignored": False, "slot": dict(s)}

    def handle_done(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        slot = int(payload["slot"])
        lesson_key = str(payload["lesson_key"])
        raw_staging = str(payload.get("staging_path", ""))
        safe_staging = self.safe_path(raw_staging)
        if not safe_staging:
            return 400, {"ok": False, "error": "invalid staging_path"}

        width = int(payload.get("videoWidth", 0))
        height = int(payload.get("videoHeight", 0))
        video_duration = float(payload.get("videoDuration") or 0.0)
        skip_remux = bool(payload.get("skipRemux", False))
        upload_err = payload.get("error")

        with self.state_lock:
            now = time.time()
            s = self.slots.get(slot)
            hb_mono = bool(s.get("heartbeat_monotonic", True)) if s else True
            if s and s.get("lesson_key") == lesson_key:
                s["state"] = "finalizing"
                s["finalizing_at"] = now
                s["last_heartbeat_at"] = now

            if skip_remux:
                ev = self._push_event_locked("spike_done", slot, lesson_key, {
                    "ok": not bool(upload_err),
                    "staging_path": safe_staging,
                    "width": width,
                    "height": height,
                    "videoDuration": video_duration,
                    "totalVideoFrames": int(payload.get("totalVideoFrames", 0)),
                    "droppedFrames": int(payload.get("droppedFrames", 0)),
                    "error": upload_err,
                })
                if s and s.get("lesson_key") == lesson_key:
                    s["state"] = "idle"
                    s["finalizing_at"] = None
                return 200, {"ok": True, "event_id": ev["id"]}

            if upload_err:
                err_msg = f"capture upload error: {upload_err}"
                self._mark_lesson_failed_locked(lesson_key, err_msg)
                if s and s.get("lesson_key") == lesson_key:
                    s["state"] = "idle"
                    s["error"] = None
                    s["finalizing_at"] = None
                ev = self._push_event_locked(
                    "remux_failed",
                    slot,
                    lesson_key,
                    {"ok": False, "errors": [err_msg], "raw_deleted": False},
                )
                return 200, {"ok": True, "failed_early": True, "event_id": ev["id"]}

        t = threading.Thread(
            target=self._finalize_worker,
            args=(slot, lesson_key, safe_staging, width, height, hb_mono, video_duration),
            daemon=True,
        )
        t.start()
        return 200, {"ok": True, "queued": True}

    def _finalize_worker(
        self,
        slot: int,
        lesson_key: str,
        staging_path: str,
        width: int,
        height: int,
        hb_mono: bool,
        video_duration: float,
    ) -> None:
        with self.state_lock:
            prog = self._load_progress_locked()
            lesson = (prog.get("lessons", {}) if prog else {}).get(lesson_key)

        if not lesson:
            res: dict[str, Any] = {
                "ok": False,
                "errors": [f"lesson {lesson_key} not in progress file"],
                "raw_deleted": False,
            }
        else:
            try:
                res = self.finalize_fn(
                    staging_path,
                    lesson,
                    recorded_width=width,
                    recorded_height=height,
                    heartbeat_monotonic=hb_mono,
                    recorded_duration=video_duration,
                )
            except Exception as exc:
                res = {"ok": False, "errors": [str(exc)], "raw_deleted": False}

        with self.state_lock:
            prog = self._load_progress_locked()
            if prog and lesson_key in prog.get("lessons", {}):
                entry = prog["lessons"][lesson_key]
                if res.get("ok"):
                    entry["status"] = "done"
                    entry["output_path"] = res.get("output_path")
                    entry["overflow"] = bool(res.get("overflow", False))
                    entry["error"] = None
                    self._save_progress_locked(prog)
                else:
                    self._mark_lesson_failed_locked(
                        lesson_key, "; ".join(res.get("errors") or ["unknown finalize failure"])
                    )

            if slot in self.slots and self.slots[slot].get("lesson_key") == lesson_key:
                self.slots[slot]["state"] = "idle"
                self.slots[slot]["finalizing_at"] = None

            ev_type = "remux_done" if res.get("ok") else "remux_failed"
            self._push_event_locked(ev_type, slot, lesson_key, res)

    def ack_event(self, event_id: int) -> None:
        with self.state_lock:
            self.acked_event_id = max(self.acked_event_id, int(event_id))

    def get_status(self) -> dict[str, Any]:
        with self.state_lock:
            unacked = [e for e in self.events if e["id"] > self.acked_event_id]
            slots_copy = {str(k): dict(v) for k, v in self.slots.items()}
            prog = self._load_progress_locked()
            summary = {"done": 0, "failed": 0, "retry_pending": 0, "pending": 0, "running": 0}
            if prog:
                for v in prog.get("lessons", {}).values():
                    st = v.get("status", "pending")
                    summary[st] = summary.get(st, 0) + 1
            staging_anchor = self.staging_dir or (self.allowed_roots[0] if self.allowed_roots else self.progress_path)
            return {
                "ok": True,
                "now": time.time(),
                "slots": slots_copy,
                "events": unacked,
                "disk": {
                    "staging_free_gb": _disk_free_gb(staging_anchor),
                    "primary_free_gb": _disk_free_gb(self.primary_root),
                },
                "summary": summary,
            }


class _Handler(BaseHTTPRequestHandler):
    server: CaptureServer

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _origin_allowed(self, origin: str) -> bool:
        if not origin:
            return True
        if "*" in self.server.cors_origins:
            return True
        local_default = f"http://127.0.0.1:{self.server.server_port}"
        allowed_set = {"http://127.0.0.1", local_default, *self.server.cors_origins}
        return origin in allowed_set

    def _cors(self) -> None:
        origin = self.headers.get("Origin", "")
        local_default = f"http://127.0.0.1:{self.server.server_port}"
        origin_ok = self._origin_allowed(origin)
        if "*" in self.server.cors_origins:
            allowed = "*"
        elif origin and origin_ok:
            allowed = origin
        else:
            allowed = local_default
        self.send_header("Access-Control-Allow-Origin", allowed)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        if origin_ok:
            self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_json(self, code: int, obj: dict[str, Any]) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(n) if n > 0 else b""

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/status":
            self._send_json(200, self.server.get_status())
        else:
            self._send_json(200, {"ok": True})

    def do_POST(self) -> None:
        origin = self.headers.get("Origin", "")
        if origin and not self._origin_allowed(origin):
            self._send_json(403, {"ok": False, "error": "origin not allowed"})
            return

        parsed = urlparse(self.path)
        route = parsed.path

        if route in ("/", "/upload"):
            qs = parse_qs(parsed.query)
            target = self.server.safe_path((qs.get("path") or [""])[0])
            mode = (qs.get("mode") or ["wb"])[0]
            if not target or mode not in ("wb", "ab"):
                self._send_json(400, {"ok": False, "error": "invalid path or mode"})
                return
            os.makedirs(os.path.dirname(target), exist_ok=True)
            data = self._read_body()
            with open(target, mode) as f:
                f.write(data)
            self._send_json(200, {"ok": True, "bytes": len(data), "total": os.path.getsize(target)})
            return

        try:
            payload = json.loads(self._read_body().decode("utf-8") or "{}")
        except json.JSONDecodeError:
            self._send_json(400, {"ok": False, "error": "invalid json"})
            return

        if route == "/slot_assign":
            safe_staging = self.server.safe_path(str(payload.get("staging_path", "")))
            if not safe_staging:
                self._send_json(400, {"ok": False, "error": "invalid staging_path"})
                return
            out = self.server.assign_slot(int(payload["slot"]), str(payload["lesson_key"]), safe_staging)
            self._send_json(200, {"ok": True, "slot": out})
        elif route == "/slot_release":
            out = self.server.release_slot(
                int(payload["slot"]),
                mark_retry=bool(payload.get("mark_retry", False)),
                error=payload.get("error"),
            )
            self._send_json(200, out)
        elif route == "/heartbeat":
            out = self.server.record_heartbeat(payload)
            self._send_json(200, {"ok": True, **out})
        elif route == "/done":
            code, out = self.server.handle_done(payload)
            self._send_json(code, out)
        elif route == "/ack":
            self.server.ack_event(int(payload["event_id"]))
            self._send_json(200, {"ok": True})
        else:
            self._send_json(404, {"ok": False, "error": f"unknown route: {route}"})


def main() -> None:
    ap = argparse.ArgumentParser(description="Parameterized local video capture server.")
    ap.add_argument("--config", default=None)
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--progress", default=None)
    ap.add_argument("--allowed-root", action="append", default=None)
    ap.add_argument("--cors-origin", action="append", default=None)
    ap.add_argument("--forbid-segment", action="append", default=None)
    ap.add_argument("--primary-root", default=None)
    ap.add_argument("--overflow-root", default=None)
    ap.add_argument("--video-subdir", default=None)
    ap.add_argument("--max-retries", type=int, default=None)
    args = ap.parse_args()

    cfg = config_loader.load_config(
        config_path=args.config,
        cli_overrides={
            "host": args.host,
            "port": args.port,
            "progress_path": args.progress,
            "allowed_roots": args.allowed_root,
            "cors_origins": args.cors_origin,
            "forbidden_path_segments": args.forbid_segment,
            "primary_root": args.primary_root,
            "overflow_root": args.overflow_root,
            "video_subdir": args.video_subdir,
            "max_retries": args.max_retries,
        },
    )
    allowed_roots = list(cfg["allowed_roots"] or [])
    if cfg["staging_dir"]:
        st_abs = os.path.abspath(cfg["staging_dir"])
        if st_abs not in [os.path.abspath(r) for r in allowed_roots]:
            allowed_roots.append(st_abs)

    srv = CaptureServer(
        host=cfg["host"],
        port=int(cfg["port"]),
        allowed_roots=allowed_roots or None,
        progress_path=cfg["progress_path"],
        max_retries=int(cfg["max_retries"]),
        cors_origins=cfg["cors_origins"],
        forbidden_path_segments=cfg["forbidden_path_segments"],
        primary_root=cfg["primary_root"],
        overflow_root=cfg["overflow_root"],
        video_subdir=cfg["video_subdir"],
        primary_reserve_gb=float(cfg["primary_reserve_gb"]),
        ffmpeg_path=cfg["ffmpeg_path"],
        staging_dir=cfg["staging_dir"],
    )
    print(
        f"capture_server listening on {cfg['host']}:{cfg['port']} (progress={cfg['progress_path']})",
        flush=True,
    )
    srv.serve_forever()


if __name__ == "__main__":
    main()
