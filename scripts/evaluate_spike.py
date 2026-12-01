"""Pre-launch 2-minute multi-window spike evaluator: 6->4 fallback and bitrate calibration."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import config_loader

DEFAULT_1080P_BPS = 1_200_000
DEFAULT_720P_BPS = 900_000
MIN_1080P_BPS = 800_000
MIN_720P_BPS = 650_000


def _avg_mb_per_hour(rows: list[dict[str, Any]]) -> float:
    rates: list[float] = []
    for r in rows:
        dur = float(r.get("duration_sec") or 0.0)
        size_mb = float(r.get("size_mb") or 0.0)
        if dur > 0 and size_mb > 0:
            rates.append(size_mb / (dur / 3600.0))
    return sum(rates) / len(rates) if rates else 0.0


def summarize_progress_hours(progress_path: str | Path) -> tuple[float, float]:
    """Compute remaining (hours_hd, hours_sd) from progress.json, ignoring done and undated lessons."""
    data = json.loads(Path(progress_path).read_text(encoding="utf-8"))
    hd_sec = 0.0
    sd_sec = 0.0
    for lesson in (data.get("lessons") or {}).values():
        if lesson.get("status") == "done":
            continue
        dur = float(lesson.get("duration_sec") or 0.0)
        if dur <= 0:
            continue
        w = int(lesson.get("expected_width") or 1920)
        h = int(lesson.get("expected_height") or 1080)
        if min(w, h) >= 900:
            hd_sec += dur
        else:
            sd_sec += dur
    return round(hd_sec / 3600.0, 2), round(sd_sec / 3600.0, 2)


def evaluate_spike(
    results: list[dict[str, Any]],
    primary_free_gb: float,
    staging_free_gb: float,
    hours_hd: float = 10.0,
    hours_sd: float = 0.0,
    primary_reserve_gb: float = 3.0,
    min_staging_gb: float = 5.0,
    max_drop_pct: float = 5.0,
) -> dict[str, Any]:
    """Evaluate multi-window spike measurements and return go/slots/bitrate calibration decision."""
    notes: list[str] = []
    ok_rows = [
        r
        for r in results
        if r.get("ok") and min(int(r.get("width", 0)), int(r.get("height", 0))) >= 360
    ]

    if staging_free_gb < min_staging_gb:
        notes.append(f"Staging free space critically low ({staging_free_gb:.2f} GB < {min_staging_gb:.1f} GB)")
    if len(ok_rows) < 4:
        notes.append(f"Too few healthy spike windows ({len(ok_rows)}/{len(results)})")

    go = (staging_free_gb >= min_staging_gb) and (len(ok_rows) >= 4)

    all_6_ok = len(results) >= 6 and len(ok_rows) == len(results)
    worst_drop = max((float(r.get("dropped_pct", 0.0)) for r in ok_rows), default=100.0)
    any_stall = any(bool(r.get("stalled", False)) for r in results)

    if all_6_ok and worst_drop <= max_drop_pct and not any_stall:
        recommended_slots = 6
        notes.append(f"6-slot spike clean (max dropped={worst_drop:.2f}%, 0 stalls)")
    else:
        recommended_slots = 4
        notes.append(
            f"Auto-fallback to 4 slots (all_6_ok={all_6_ok}, max_drop={worst_drop:.2f}%, any_stall={any_stall})"
        )

    def _is_hd_row(r: dict[str, Any]) -> bool:
        if "is_1080p" in r:
            return bool(r["is_1080p"])
        if "is_hd" in r:
            return bool(r["is_hd"])
        return min(int(r.get("width") or 1920), int(r.get("height") or 1080)) >= 900

    rows_hd = [r for r in ok_rows if _is_hd_row(r)]
    rows_sd = [r for r in ok_rows if not _is_hd_row(r)]
    mb_h_hd = _avg_mb_per_hour(rows_hd) or 450.0
    mb_h_sd = _avg_mb_per_hour(rows_sd) or 350.0
    extrapolated_gb = round((mb_h_hd * hours_hd + mb_h_sd * hours_sd) / 1024.0, 2)

    usable_primary = max(0.0, primary_free_gb - primary_reserve_gb)
    primary_drive_ok = primary_free_gb >= (extrapolated_gb + primary_reserve_gb)

    cal_hd = DEFAULT_1080P_BPS
    cal_sd = DEFAULT_720P_BPS
    if not primary_drive_ok and extrapolated_gb > 0:
        ratio = max(0.5, min(0.95, usable_primary / extrapolated_gb))
        cal_hd = max(MIN_1080P_BPS, min(DEFAULT_1080P_BPS, int(round(DEFAULT_1080P_BPS * ratio / 50_000) * 50_000)))
        cal_sd = max(MIN_720P_BPS, min(DEFAULT_720P_BPS, int(round(DEFAULT_720P_BPS * ratio / 50_000) * 50_000)))
        if cal_hd == DEFAULT_1080P_BPS:
            cal_hd = DEFAULT_1080P_BPS - 50_000
        if cal_sd == DEFAULT_720P_BPS:
            cal_sd = DEFAULT_720P_BPS - 50_000
        notes.append(
            f"Projected {extrapolated_gb:.2f} GB exceeds primary usable {usable_primary:.2f} GB; "
            f"calibrated bitrates to {cal_hd}/{cal_sd} bps"
        )

    return {
        "go": go,
        "recommended_slots": recommended_slots,
        "extrapolated_gb": extrapolated_gb,
        "primary_drive_ok": primary_drive_ok,
        "calibrated_1080p_bps": cal_hd,
        "calibrated_720p_bps": cal_sd,
        "mb_per_hour_1080p": round(mb_h_hd, 1),
        "mb_per_hour_720p": round(mb_h_sd, 1),
        "notes": notes,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Evaluate 2-minute multi-window spike results.")
    ap.add_argument("--results", required=True, help="Path to spike results JSON array")
    ap.add_argument("--primary-free-gb", type=float, required=True)
    ap.add_argument("--staging-free-gb", type=float, required=True)
    ap.add_argument("--progress", default=None, help="Optional progress.json to auto-sum HD/SD hours")
    ap.add_argument("--hours-hd", type=float, default=None)
    ap.add_argument("--hours-sd", type=float, default=None)
    ap.add_argument("--config", default=None)
    args = ap.parse_args()

    cfg = config_loader.load_config(config_path=args.config)
    rows = json.loads(Path(args.results).read_text(encoding="utf-8"))
    if args.progress:
        hours_hd, hours_sd = summarize_progress_hours(args.progress)
    else:
        hours_hd = 10.0 if args.hours_hd is None else args.hours_hd
        hours_sd = 0.0 if args.hours_sd is None else args.hours_sd

    out = evaluate_spike(
        rows,
        primary_free_gb=args.primary_free_gb,
        staging_free_gb=args.staging_free_gb,
        hours_hd=hours_hd,
        hours_sd=hours_sd,
        primary_reserve_gb=float(cfg["primary_reserve_gb"]),
        min_staging_gb=float(cfg["min_free_gb"]),
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    sys.exit(0 if out["go"] else 1)


if __name__ == "__main__":
    main()
