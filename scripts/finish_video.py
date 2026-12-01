"""Lossless H.264 remux (.webm -> .mp4), 5-point automated QC, and disk-overflow guard."""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import config_loader
import init_queue

_MOVE_LOCK = threading.Lock()


def resolve_ffmpeg(explicit_path: str | None = None) -> str:
    """Locate an FFmpeg binary via explicit path, env var, imageio-ffmpeg, or PATH."""
    candidates = [
        explicit_path,
        os.environ.get("FFMPEG_PATH"),
        os.environ.get("CAPTURE_FFMPEG_PATH"),
    ]
    for cand in candidates:
        if cand and os.path.exists(cand):
            return cand

    try:
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and os.path.exists(bundled):
            return bundled
    except Exception:
        pass

    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path

    raise FileNotFoundError(
        "FFmpeg binary not found. Set FFMPEG_PATH, install imageio-ffmpeg, or add ffmpeg to PATH."
    )


def remux_webm_to_mp4(
    webm_path: str,
    mp4_path: str,
    timeout_sec: int = 300,
    ffmpeg_bin: str | None = None,
) -> None:
    """Losslessly copy video stream and transcode audio to AAC 128k with +faststart."""
    ffmpeg = resolve_ffmpeg(ffmpeg_bin)
    os.makedirs(os.path.dirname(os.path.abspath(mp4_path)), exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-fflags", "+genpts",
        "-i", webm_path,
        "-map", "0:v:0", "-map", "0:a:0",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        mp4_path,
    ]
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
    )
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg remux failed (rc={r.returncode}): {r.stderr.strip()}")


def probe_video_audio(
    mp4_path: str,
    timeout_sec: int = 300,
    ffmpeg_bin: str | None = None,
) -> dict[str, Any]:
    """Inspect width, height, duration, video frame count, and audio mean_volume."""
    ffmpeg = resolve_ffmpeg(ffmpeg_bin)
    r_vid = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", mp4_path, "-map", "0:v:0", "-c", "copy", "-f", "null", os.devnull],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
    )
    dur = None
    width = height = 0
    frame_count = 0

    for line in r_vid.stderr.splitlines():
        s = line.strip()
        if dur is None and s.startswith("Duration:") and "N/A" not in s:
            m_d = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", s)
            if m_d:
                dur = int(m_d.group(1)) * 3600 + int(m_d.group(2)) * 60 + float(m_d.group(3))
        if width == 0 and "Video:" in s:
            m_dim = re.search(r",\s*(\d{2,5})x(\d{2,5})(?:\s|,|\[|$)", s)
            if m_dim:
                width, height = int(m_dim.group(1)), int(m_dim.group(2))
        m_fr = re.findall(r"frame=\s*(\d+)", s)
        if m_fr:
            frame_count = int(m_fr[-1])

    r_aud = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", mp4_path, "-vn", "-af", "volumedetect", "-f", "null", os.devnull],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
    )
    mean_db = None
    for line in r_aud.stderr.splitlines():
        m_db = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", line)
        if m_db:
            mean_db = float(m_db.group(1))

    return {
        "duration_sec": dur,
        "width": width,
        "height": height,
        "frame_count": frame_count,
        "mean_db": mean_db,
        "size_bytes": os.path.getsize(mp4_path) if os.path.exists(mp4_path) else 0,
    }


def sample_frame_metrics(
    mp4_path: str,
    timestamps: list[float],
    ffmpeg_bin: str | None = None,
) -> dict[str, Any]:
    """Extract tiny 160px-wide frames at given timestamps in memory and compute brightness/diff."""
    ffmpeg = resolve_ffmpeg(ffmpeg_bin)
    frames: list[np.ndarray] = []
    brightnesses: list[float] = []
    for t in timestamps:
        r = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-ss", f"{max(0.0, float(t)):.2f}",
                "-i", mp4_path,
                "-frames:v", "1",
                "-vf", "scale=160:-2",
                "-f", "image2pipe", "-vcodec", "png", "-",
            ],
            capture_output=True,
            timeout=30,
        )
        if r.returncode != 0 or not r.stdout:
            continue
        img = Image.open(io.BytesIO(r.stdout)).convert("RGB")
        arr = np.asarray(img, dtype=np.float32)
        frames.append(arr)
        brightnesses.append(float(arr.mean()))

    if not frames:
        return {
            "sampled_count": 0,
            "mean_brightness_min": 0.0,
            "mean_brightness_max": 0.0,
            "max_pair_diff": 0.0,
        }

    pair_diffs: list[float] = []
    for i in range(len(frames)):
        for j in range(i + 1, len(frames)):
            if frames[i].shape == frames[j].shape:
                pair_diffs.append(float(np.abs(frames[i] - frames[j]).mean()))

    return {
        "sampled_count": len(frames),
        "mean_brightness_min": round(min(brightnesses), 3),
        "mean_brightness_max": round(max(brightnesses), 3),
        "max_pair_diff": round(max(pair_diffs) if pair_diffs else 0.0, 3),
    }


def verify_mp4(
    mp4_path: str,
    expected_duration: float,
    expected_width: int,
    expected_height: int,
    qc_timestamps: list[float],
    is_ppt: bool = False,
    min_size_bytes: int | None = None,
    heartbeat_monotonic: bool = True,
    ffmpeg_bin: str | None = None,
) -> dict[str, Any]:
    """Execute 5-point automated quality checks against an output MP4."""
    probe = probe_video_audio(mp4_path, ffmpeg_bin=ffmpeg_bin)
    errors: list[str] = []
    checks: dict[str, bool] = {}

    if expected_duration <= 0:
        return {
            "ok": False,
            "checks": {"duration": False},
            "errors": ["missing_duration: expected_duration and videoDuration are both <= 0"],
            "metrics": {**probe, "size_mb": round(probe["size_bytes"] / 1_000_000, 2)},
        }

    # 1) Resolution & stream presence
    w, h = probe["width"], probe["height"]
    res_ok = w > 0 and h > 0 and min(w, h) >= 360
    if expected_width > 0 and expected_height > 0:
        res_ok = res_ok and (w == expected_width and h == expected_height)
    checks["resolution"] = res_ok
    if not res_ok:
        errors.append(
            f"resolution mismatch: got {w}x{h}, expected {expected_width}x{expected_height} (min>=360)"
        )

    # 2) Duration within <= 2%
    dur = probe["duration_sec"]
    diff_pct = (
        round(abs(dur - expected_duration) / expected_duration * 100.0, 3)
        if dur is not None
        else 100.0
    )
    dur_ok = dur is not None and diff_pct <= 2.0
    checks["duration"] = dur_ok
    if not dur_ok:
        errors.append(f"duration deviation {diff_pct}% (got {dur}s, expected {expected_duration}s)")

    # 3) Audio loudness > -60 dB
    mean_db = probe["mean_db"]
    aud_ok = mean_db is not None and mean_db > -60.0
    checks["audio"] = aud_ok
    if not aud_ok:
        errors.append(f"audio silent or missing (mean_db={mean_db})")

    # 4) Non-black + non-frozen + continuous frames
    effective_ts = qc_timestamps or init_queue.select_qc_timestamps([], expected_duration)
    clamped_ts = [
        min(max(0.2, float(t)), max(0.3, (dur or expected_duration) - 0.3))
        for t in effective_ts
    ]
    visual = sample_frame_metrics(mp4_path, clamped_ts, ffmpeg_bin=ffmpeg_bin)
    min_frames = max(10, int(expected_duration * 5))
    frames_ok = probe["frame_count"] >= min_frames and heartbeat_monotonic
    not_black = visual["sampled_count"] >= 2 and visual["mean_brightness_min"] > 5.0
    not_frozen = visual["sampled_count"] >= 2 and visual["max_pair_diff"] > 0.5

    checks["visual"] = frames_ok and not_black and not_frozen
    if not frames_ok:
        errors.append(
            f"frames check failed (frame_count={probe['frame_count']} < {min_frames} or heartbeat_monotonic={heartbeat_monotonic})"
        )
    if not not_black:
        errors.append(
            f"black screen detected (mean_brightness_min={visual['mean_brightness_min']}, sampled={visual['sampled_count']})"
        )
    if not not_frozen:
        errors.append(
            f"frozen video detected (max_pair_diff={visual['max_pair_diff']} <= 0.5, is_ppt={is_ppt})"
        )

    # 5) Size threshold
    if min_size_bytes is None:
        min_size_bytes = 3_000_000 if expected_duration < 600.0 else 10_000_000
    size_ok = probe["size_bytes"] >= min_size_bytes
    checks["size"] = size_ok
    if not size_ok:
        errors.append(f"size too small ({probe['size_bytes']} < {min_size_bytes})")

    metrics = {
        **probe,
        "diff_pct": diff_pct,
        "size_mb": round(probe["size_bytes"] / 1_000_000, 2),
        **visual,
        "heartbeat_monotonic": heartbeat_monotonic,
    }
    return {"ok": len(errors) == 0, "checks": checks, "errors": errors, "metrics": metrics}


def _default_disk_free(path: str) -> int:
    p = Path(os.path.abspath(path))
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(str(p)).free


def _join_dest_dir(root: str, course_dir: str, subdir: str) -> str:
    parts = [root]
    if course_dir:
        parts.append(course_dir)
    if subdir:
        parts.append(subdir)
    return os.path.join(*parts)


def _contains_forbidden_segment(path: str, forbidden: set[str]) -> bool:
    if not forbidden:
        return False
    rp = os.path.realpath(os.path.abspath(path))
    parts_cf = {p.casefold() for p in Path(rp).parts}
    return bool(parts_cf & forbidden)


def finalize_lesson(
    webm_path: str,
    lesson: dict[str, Any],
    recorded_width: int,
    recorded_height: int,
    primary_root: str = "./output",
    overflow_root: str | None = None,
    video_subdir: str = "",
    min_free_gb: float = 3.0,
    min_size_bytes: int | None = None,
    disk_free_fn: Callable[[str], int] | None = None,
    heartbeat_monotonic: bool = True,
    delete_raw_on_pass: bool = True,
    recorded_duration: float | None = None,
    ffmpeg_bin: str | None = None,
    forbidden_path_segments: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    """Remux staging .webm -> .mp4, verify all 5 QC checks, move to primary/overflow, clean up raw."""
    if not os.path.exists(webm_path):
        return {
            "ok": False,
            "output_path": None,
            "overflow": False,
            "size_mb": 0.0,
            "metrics": {},
            "errors": [f"raw webm not found: {webm_path}"],
            "raw_deleted": False,
        }

    expected_duration = float(lesson.get("duration_sec") or 0.0)
    if expected_duration <= 0 and recorded_duration is not None:
        expected_duration = float(recorded_duration or 0.0)

    tmp_mp4 = webm_path + ".tmp.mp4"
    try:
        remux_webm_to_mp4(webm_path, tmp_mp4, ffmpeg_bin=ffmpeg_bin)
        qc = verify_mp4(
            tmp_mp4,
            expected_duration=expected_duration,
            expected_width=int(recorded_width),
            expected_height=int(recorded_height),
            qc_timestamps=lesson.get("qc_timestamps") or [],
            is_ppt=bool(lesson.get("is_ppt", False)),
            min_size_bytes=min_size_bytes,
            heartbeat_monotonic=heartbeat_monotonic,
            ffmpeg_bin=ffmpeg_bin,
        )
    except Exception as exc:
        if os.path.exists(tmp_mp4):
            try:
                os.remove(tmp_mp4)
            except OSError:
                pass
        return {
            "ok": False,
            "output_path": None,
            "overflow": False,
            "size_mb": 0.0,
            "metrics": {},
            "errors": [str(exc)],
            "raw_deleted": False,
        }

    if not qc["ok"]:
        if os.path.exists(tmp_mp4):
            try:
                os.remove(tmp_mp4)
            except OSError:
                pass
        return {
            "ok": False,
            "output_path": None,
            "overflow": False,
            "size_mb": qc["metrics"].get("size_mb", 0.0),
            "metrics": qc["metrics"],
            "errors": qc["errors"],
            "raw_deleted": False,
        }

    mp4_size = os.path.getsize(tmp_mp4)
    free_fn = disk_free_fn or _default_disk_free
    threshold_bytes = mp4_size + int(min_free_gb * (1024**3))

    def _cleanup_tmp() -> None:
        if os.path.exists(tmp_mp4):
            try:
                os.remove(tmp_mp4)
            except OSError:
                pass

    forbidden_set = {seg.strip().casefold() for seg in (forbidden_path_segments or []) if seg and seg.strip()}

    def _deliver_to(dest_dir: str) -> str:
        dest_path = os.path.join(dest_dir, lesson["out_name"])
        if _contains_forbidden_segment(dest_path, forbidden_set):
            raise PermissionError(f"forbidden_path_segments blocked write to {dest_path}")
        os.makedirs(dest_dir, exist_ok=True)
        dest_tmp = dest_path + ".moving"
        if os.path.exists(dest_tmp):
            os.remove(dest_tmp)
        try:
            shutil.move(tmp_mp4, dest_tmp)
            os.replace(dest_tmp, dest_path)
            return dest_path
        except Exception:
            if os.path.exists(dest_tmp):
                try:
                    os.remove(dest_tmp)
                except OSError:
                    pass
            raise

    course_dir = str(lesson.get("course_dir") or lesson.get("course") or "")
    eff_subdir = str(lesson.get("output_subdir") if lesson.get("output_subdir") is not None else video_subdir)
    primary_dir = _join_dest_dir(primary_root, course_dir, eff_subdir)
    overflow_dir = _join_dest_dir(overflow_root, course_dir, "") if overflow_root else None

    with _MOVE_LOCK:
        primary_free = free_fn(primary_root)
        if primary_free >= threshold_bytes:
            try:
                dest_path = _deliver_to(primary_dir)
                overflow = False
            except OSError as exc:
                if not overflow_dir or not os.path.exists(tmp_mp4):
                    _cleanup_tmp()
                    return {
                        "ok": False,
                        "output_path": None,
                        "overflow": False,
                        "size_mb": qc["metrics"].get("size_mb", 0.0),
                        "metrics": qc["metrics"],
                        "errors": [f"primary move failed ({exc}) and no overflow_root available"],
                        "raw_deleted": False,
                    }
                try:
                    dest_path = _deliver_to(overflow_dir)
                    overflow = True
                except OSError as exc2:
                    _cleanup_tmp()
                    return {
                        "ok": False,
                        "output_path": None,
                        "overflow": True,
                        "size_mb": qc["metrics"].get("size_mb", 0.0),
                        "metrics": qc["metrics"],
                        "errors": [f"overflow move failed: {exc2}"],
                        "raw_deleted": False,
                    }
        else:
            if not overflow_dir:
                _cleanup_tmp()
                return {
                    "ok": False,
                    "output_path": None,
                    "overflow": False,
                    "size_mb": qc["metrics"].get("size_mb", 0.0),
                    "metrics": qc["metrics"],
                    "errors": [
                        f"primary disk free ({primary_free / (1024**3):.2f} GiB) below threshold and no overflow_root configured"
                    ],
                    "raw_deleted": False,
                }
            try:
                dest_path = _deliver_to(overflow_dir)
                overflow = True
            except OSError as exc:
                _cleanup_tmp()
                return {
                    "ok": False,
                    "output_path": None,
                    "overflow": True,
                    "size_mb": qc["metrics"].get("size_mb", 0.0),
                    "metrics": qc["metrics"],
                    "errors": [f"overflow move failed: {exc}"],
                    "raw_deleted": False,
                }

    if not os.path.exists(dest_path) or os.path.getsize(dest_path) != mp4_size:
        return {
            "ok": False,
            "output_path": None,
            "overflow": overflow,
            "size_mb": qc["metrics"].get("size_mb", 0.0),
            "metrics": qc["metrics"],
            "errors": ["destination verification failed after move"],
            "raw_deleted": False,
        }

    raw_deleted = False
    if delete_raw_on_pass and os.path.exists(webm_path):
        try:
            os.remove(webm_path)
            raw_deleted = True
        except OSError:
            raw_deleted = False

    return {
        "ok": True,
        "output_path": dest_path,
        "overflow": overflow,
        "size_mb": qc["metrics"]["size_mb"],
        "metrics": qc["metrics"],
        "errors": [],
        "raw_deleted": raw_deleted,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Manually remux and QC a single captured lesson.")
    ap.add_argument("webm_path")
    ap.add_argument("lesson_json")
    ap.add_argument("width", type=int)
    ap.add_argument("height", type=int)
    ap.add_argument("--primary-root", default=None)
    ap.add_argument("--overflow-root", default=None)
    ap.add_argument("--video-subdir", default=None)
    ap.add_argument("--recorded-duration", type=float, default=None)
    ap.add_argument("--config", default=None)
    args = ap.parse_args()

    cfg = config_loader.load_config(
        config_path=args.config,
        cli_overrides={
            "primary_root": args.primary_root,
            "overflow_root": args.overflow_root,
            "video_subdir": args.video_subdir,
        },
    )
    lesson_obj = json.loads(Path(args.lesson_json).read_text(encoding="utf-8"))
    out = finalize_lesson(
        args.webm_path,
        lesson_obj,
        args.width,
        args.height,
        primary_root=cfg["primary_root"],
        overflow_root=cfg["overflow_root"],
        video_subdir=cfg["video_subdir"],
        min_free_gb=cfg["primary_reserve_gb"],
        recorded_duration=args.recorded_duration,
        ffmpeg_bin=cfg["ffmpeg_path"],
        forbidden_path_segments=cfg["forbidden_path_segments"],
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    sys.exit(0 if out["ok"] else 1)


if __name__ == "__main__":
    main()
