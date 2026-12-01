"""Parameterized CLI helper for slot rotation against capture_server."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import config_loader

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get_json(base_url: str, path: str) -> dict[str, Any]:
    with _OPENER.open(base_url.rstrip("/") + path, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_json(base_url: str, path: str, obj: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=json.dumps(obj).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with _OPENER.open(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser(description="Slot rotation CLI for silent-video-capture.")
    ap.add_argument("--config", default=None)
    ap.add_argument("--server", default=None, help="Base server URL (e.g. http://127.0.0.1:18765)")
    ap.add_argument("--progress", default=None)
    ap.add_argument("--staging-dir", default=None)
    ap.add_argument("--slots-map", default=None)
    ap.add_argument("cmd", nargs="?", default="status", choices=["status", "ack", "assign", "release"])
    ap.add_argument("args", nargs="*")
    ns = ap.parse_args()

    cfg = config_loader.load_config(
        config_path=ns.config,
        cli_overrides={
            "progress_path": ns.progress,
            "staging_dir": ns.staging_dir,
            "slots_map_path": ns.slots_map,
        },
    )
    base_url = ns.server or os.environ.get("CAPTURE_SERVER") or f"http://{cfg['host']}:{cfg['port']}"
    prog_path = Path(cfg["progress_path"])
    slots_map_path = Path(cfg["slots_map_path"])
    staging_dir = Path(cfg["staging_dir"])

    if ns.cmd == "status":
        st = get_json(base_url, "/status")
        prog = json.loads(prog_path.read_text(encoding="utf-8")) if prog_path.exists() else {"queue_order": [], "lessons": {}}
        pages = json.loads(slots_map_path.read_text(encoding="utf-8")) if slots_map_path.exists() else {}
        pend = [k for k in prog.get("queue_order", []) if prog["lessons"][k]["status"] in ("retry_pending", "pending")]
        print("SUMMARY:", json.dumps(st["summary"]), "DISK:", json.dumps(st["disk"]))
        for ev in st["events"]:
            r = ev.get("result", {})
            print(f"EVENT id={ev['id']} type={ev['type']} slot={ev['slot']} key={ev['lesson_key']} ok={r.get('ok')} size={r.get('size_mb')} err={r.get('errors')}")
        for sid in sorted(st["slots"], key=int):
            s = st["slots"][sid]
            print(f"SLOT {sid} (page {pages.get(sid)}): {s['lesson_key']} state={s['state']} {s['cur']:.0f}/{s['dur']:.0f}s frames={s['total_video_frames']} drop={s['dropped_frames']} err={s.get('error')}")
        print("NEXT_PENDING:")
        for k in pend[:6]:
            lesson = prog["lessons"][k]
            print(f"  {k}: dur={lesson['duration_sec']/60:.1f}m bps={lesson['video_bps']} stop_before={lesson.get('stop_before_end_sec', 0)} url={lesson['url']}")
    elif ns.cmd == "ack":
        for eid in ns.args:
            print(json.dumps(post_json(base_url, "/ack", {"event_id": int(eid)}), ensure_ascii=False))
    elif ns.cmd == "assign":
        if len(ns.args) < 2:
            ap.error("assign requires <slot> <lesson_key>")
        slot = int(ns.args[0])
        key = ns.args[1]
        staging = str((staging_dir / f"{key}.webm").resolve())
        print(json.dumps(post_json(base_url, "/slot_assign", {"slot": slot, "lesson_key": key, "staging_path": staging}), ensure_ascii=False))
    elif ns.cmd == "release":
        if len(ns.args) < 1:
            ap.error("release requires <slot> [retry] [error]")
        slot = int(ns.args[0])
        mark_retry = len(ns.args) > 1 and ns.args[1] == "retry"
        err = ns.args[2] if len(ns.args) > 2 else None
        print(json.dumps(post_json(base_url, "/slot_release", {"slot": slot, "mark_retry": mark_retry, "error": err}), ensure_ascii=False))


if __name__ == "__main__":
    main()
