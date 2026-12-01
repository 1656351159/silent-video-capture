"""Build generic LPT capture queues and crash-resumable progress.json state."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import config_loader


def select_qc_timestamps(slides: list[dict[str, Any]], duration_sec: float) -> list[float]:
    """Select 2-5 interior timestamps away from start/end fades and slide transitions."""
    if duration_sec <= 0:
        return []

    margin = min(10.0, max(1.0, duration_sec * 0.05))
    lo = margin
    hi = max(lo + 1.0, duration_sec - margin)

    if len(slides) >= 2:
        raw_pts: list[float] = []
        for s in slides:
            start_s = float(s.get("start_sec", s.get("rep_sec", 0.0)))
            end_s = float(s.get("end_sec", 0.0))
            if end_s > start_s + 2.0:
                t = (start_s + end_s) / 2.0
            else:
                t = float(s.get("rep_sec", start_s))
            t = max(lo, min(hi, t))
            if not raw_pts or abs(t - raw_pts[-1]) >= 2.0:
                raw_pts.append(round(t, 2))
        if len(raw_pts) >= 2:
            if len(raw_pts) <= 5:
                return raw_pts
            idxs = [round(i * (len(raw_pts) - 1) / 4) for i in range(5)]
            picked: list[float] = []
            for idx in idxs:
                val = raw_pts[idx]
                if val not in picked:
                    picked.append(val)
            if len(picked) >= 2:
                return picked

    return [round(duration_sec * frac, 2) for frac in (0.1, 0.3, 0.5, 0.7, 0.9)]


def build_lessons(raw_items: list[dict[str, Any]] | dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize a generic lessons list into LPT-ordered lesson specs.

    Dated lessons (duration_sec > 0) are sorted longest-first (-duration_sec, lesson_key).
    Undated lessons (duration_sec omitted or <= 0) are appended afterward in original input order.
    """
    if isinstance(raw_items, dict):
        items = raw_items.get("lessons")
        if not isinstance(items, list):
            raise ValueError("Input object must contain a 'lessons' list")
    elif isinstance(raw_items, list):
        items = raw_items
    else:
        raise ValueError("Input must be a list of lesson objects or {'lessons': [...]}")

    seen_keys: set[str] = set()
    dated: list[dict[str, Any]] = []
    undated: list[dict[str, Any]] = []

    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each lesson entry must be a JSON object")
        lesson_key = str(item.get("lesson_key") or "").strip()
        if not lesson_key:
            raise ValueError("Lesson entry is missing required 'lesson_key'")
        if lesson_key in seen_keys:
            raise ValueError(f"duplicate lesson_key: {lesson_key}")
        seen_keys.add(lesson_key)

        url = str(item.get("url") or "").strip()
        if not url:
            raise ValueError(f"Lesson '{lesson_key}' is missing required 'url'")

        course = str(item.get("course") or "default").strip() or "default"
        course_dir = str(item.get("course_dir") or course).strip() or "default"
        out_name = str(item.get("out_name") or f"{lesson_key}.mp4").strip()
        if not out_name.lower().endswith(".mp4"):
            out_name += ".mp4"

        width = int(item.get("expected_width") or 1920)
        height = int(item.get("expected_height") or 1080)
        duration_sec = float(item.get("duration_sec") or 0.0)
        if duration_sec < 0:
            duration_sec = 0.0

        default_video_bps = 1_200_000 if min(width, height) >= 900 else 900_000
        video_bps = int(item.get("video_bps") or default_video_bps)
        audio_bps = int(item.get("audio_bps") or 128_000)

        slides = item.get("slides") or []
        explicit_qc = item.get("qc_timestamps")
        if isinstance(explicit_qc, list) and explicit_qc:
            qc_timestamps = [round(float(t), 2) for t in explicit_qc]
        else:
            qc_timestamps = select_qc_timestamps(slides, duration_sec)

        entry: dict[str, Any] = {
            "lesson_key": lesson_key,
            "course": course,
            "course_dir": course_dir,
            "out_name": out_name,
            "url": url,
            "duration_sec": duration_sec,
            "expected_width": width,
            "expected_height": height,
            "video_bps": video_bps,
            "audio_bps": audio_bps,
            "qc_timestamps": qc_timestamps,
            "is_ppt": bool(item.get("is_ppt", len(slides) > 0)),
            "stop_before_end_sec": float(item.get("stop_before_end_sec") or 0.0),
            "status": "pending",
            "retries": 0,
            "output_path": None,
            "overflow": False,
            "error": None,
        }
        if "output_subdir" in item and item["output_subdir"] is not None:
            entry["output_subdir"] = str(item["output_subdir"])

        if duration_sec > 0:
            dated.append(entry)
        else:
            undated.append(entry)

    dated.sort(key=lambda x: (-x["duration_sec"], x["lesson_key"]))
    return dated + undated


def init_progress_file(
    progress_path: str | Path,
    lessons: list[dict[str, Any]],
    resume: bool = True,
    max_slots: int = 6,
) -> dict[str, Any]:
    """Create or resume progress.json atomically, preserving done/retry/failed states."""
    existing_lessons: dict[str, dict[str, Any]] = {}
    existing_max_slots = max_slots
    p = Path(progress_path)
    if resume and p.exists():
        old = json.loads(p.read_text(encoding="utf-8"))
        existing_lessons = old.get("lessons", {})
        existing_max_slots = int(old.get("max_slots", max_slots))

    merged: dict[str, dict[str, Any]] = {}
    for lesson in lessons:
        key = lesson["lesson_key"]
        entry = dict(lesson)
        prev = existing_lessons.get(key)
        if prev and prev.get("status") == "done":
            entry["status"] = "done"
            entry["retries"] = int(prev.get("retries", 0))
            entry["output_path"] = prev.get("output_path")
            entry["overflow"] = bool(prev.get("overflow", False))
            entry["error"] = None
        elif prev and prev.get("status") in ("retry_pending", "failed"):
            entry["status"] = prev["status"]
            entry["retries"] = int(prev.get("retries", 0))
            entry["error"] = prev.get("error")
        merged[key] = entry

    state = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "max_slots": existing_max_slots,
        "queue_order": [x["lesson_key"] for x in lessons],
        "lessons": merged,
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return state


def main() -> None:
    ap = argparse.ArgumentParser(description="Initialize generic LPT video capture queue.")
    ap.add_argument("--input", required=True, help="Path to lessons JSON manifest")
    ap.add_argument("--output", default=None, help="Output progress.json path (defaults to config progress_path)")
    ap.add_argument("--no-resume", action="store_true", help="Reset existing progress instead of resuming")
    ap.add_argument("--max-slots", type=int, default=6, help="Maximum concurrent capture slots")
    ap.add_argument("--config", default=None, help="Optional JSON config file")
    args = ap.parse_args()

    cfg = config_loader.load_config(config_path=args.config, cli_overrides={"progress_path": args.output})
    raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
    lessons = build_lessons(raw)
    out_path = cfg["progress_path"]
    state = init_progress_file(out_path, lessons, resume=not args.no_resume, max_slots=args.max_slots)

    total_h = sum(x["duration_sec"] for x in lessons) / 3600.0
    undated_count = sum(1 for x in lessons if x["duration_sec"] <= 0)
    print(
        json.dumps(
            {
                "ok": True,
                "count": len(lessons),
                "undated_count": undated_count,
                "total_hours": round(total_h, 2),
                "first_6": state["queue_order"][:6],
                "output": str(out_path),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
