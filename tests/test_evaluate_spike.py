import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import evaluate_spike as es


def _ok_row(key, is_hd=True, size_mb=15.0, dropped_pct=1.0, w=1920, h=1080, stalled=False, ok=True):
    return {
        "lesson_key": key,
        "is_1080p": is_hd,
        "ok": ok,
        "duration_sec": 120.0,
        "size_mb": size_mb,
        "dropped_pct": dropped_pct,
        "stalled": stalled,
        "width": w,
        "height": h,
    }


SAMPLE_KEYS = [f"course_a_L0{i}" for i in range(1, 7)]


def test_spike_6_way_healthy_approves_6_slots():
    rows = [
        _ok_row("course_a_L01", True, 14.0),
        _ok_row("course_a_L02", True, 10.0, w=720, h=1280),
        _ok_row("course_b_L01", True, 15.0),
        _ok_row("course_b_L02", True, 15.0),
        _ok_row("course_c_L01", False, 10.0, w=1280, h=720),
        _ok_row("course_c_L02", False, 10.0, w=1280, h=720),
    ]
    res = es.evaluate_spike(rows, primary_free_gb=32.0, staging_free_gb=45.0, hours_hd=40.0, hours_sd=8.0)
    assert res["go"] is True
    assert res["recommended_slots"] == 6
    assert res["primary_drive_ok"] is True
    assert res["calibrated_1080p_bps"] == 1_200_000
    assert res["calibrated_720p_bps"] == 900_000


def test_spike_high_drop_rate_falls_back_to_4_slots():
    rows = [_ok_row(k, is_hd=(i < 4), dropped_pct=7.5) for i, k in enumerate(SAMPLE_KEYS)]
    res = es.evaluate_spike(rows, primary_free_gb=32.0, staging_free_gb=45.0, hours_hd=40.0, hours_sd=8.0)
    assert res["go"] is True
    assert res["recommended_slots"] == 4


def test_spike_disk_shortage_flagged_and_bitrate_calibrated():
    rows = [_ok_row(k, is_hd=(i < 4), size_mb=30.0) for i, k in enumerate(SAMPLE_KEYS)]
    res = es.evaluate_spike(rows, primary_free_gb=25.0, staging_free_gb=45.0, hours_hd=40.0, hours_sd=8.0)
    assert res["primary_drive_ok"] is False
    assert 800_000 <= res["calibrated_1080p_bps"] < 1_200_000
    assert 650_000 <= res["calibrated_720p_bps"] < 900_000


def test_spike_no_go_when_staging_critically_low_or_all_failed():
    rows = [_ok_row(k, ok=False) for k in SAMPLE_KEYS]
    res = es.evaluate_spike(rows, primary_free_gb=32.0, staging_free_gb=4.0, hours_hd=10.0, hours_sd=2.0)
    assert res["go"] is False


def test_summarize_progress_hours_splits_hd_sd_and_skips_undated(tmp_path):
    prog = tmp_path / "video_progress.json"
    prog.write_text(
        json.dumps(
            {
                "lessons": {
                    "hd1": {"duration_sec": 3600.0, "expected_width": 1920, "expected_height": 1080, "status": "pending"},
                    "hd_done": {"duration_sec": 7200.0, "expected_width": 1920, "expected_height": 1080, "status": "done"},
                    "sd1": {"duration_sec": 1800.0, "expected_width": 1280, "expected_height": 720, "status": "pending"},
                    "undated": {"duration_sec": 0.0, "expected_width": 1920, "expected_height": 1080, "status": "pending"},
                }
            }
        ),
        encoding="utf-8",
    )
    hours_hd, hours_sd = es.summarize_progress_hours(prog)
    assert hours_hd == 1.0
    assert hours_sd == 0.5


def test_evaluate_spike_infers_sd_from_dimensions_and_cli_loads_config_thresholds(tmp_path):
    # Rows without explicit is_1080p/is_hd flags (like raw spike_done payloads)
    rows = [
        {"lesson_key": f"sd_{i}", "ok": True, "duration_sec": 120.0, "size_mb": 10.0, "dropped_pct": 0.5, "stalled": False, "width": 1280, "height": 720}
        for i in range(6)
    ]
    res = es.evaluate_spike(rows, primary_free_gb=50.0, staging_free_gb=20.0, hours_hd=0.0, hours_sd=10.0)
    assert res["mb_per_hour_720p"] == 300.0
    assert res["extrapolated_gb"] == round(300.0 * 10.0 / 1024.0, 2)

    # CLI respects min_free_gb from --config (set high to 25.0 -> go=False with staging_free_gb=20.0)
    import subprocess
    res_file = tmp_path / "spike.json"
    res_file.write_text(json.dumps(rows), encoding="utf-8")
    cfg_file = tmp_path / "cfg.json"
    cfg_file.write_text(json.dumps({"min_free_gb": 25.0, "primary_reserve_gb": 3.0}), encoding="utf-8")
    r = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "evaluate_spike.py"),
            "--results", str(res_file),
            "--primary-free-gb", "50.0",
            "--staging-free-gb", "20.0",
            "--hours-hd", "0", "--hours-sd", "10",
            "--config", str(cfg_file),
        ],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 1
    assert json.loads(r.stdout)["go"] is False
