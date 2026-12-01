import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import init_queue as mod


def test_build_lessons_lpt_order_defaults_and_undated_tail():
    raw = {
        "lessons": [
            {
                "lesson_key": "course_b_L01",
                "course": "course_b",
                "url": "https://lms.example.com/b/1",
                "duration_sec": 1200.0,
                "expected_width": 1280,
                "expected_height": 720,
                "stop_before_end_sec": 0.8,
            },
            {
                "lesson_key": "course_c_L01",
                "url": "https://lms.example.com/c/1",
            },
            {
                "lesson_key": "course_a_L01",
                "course": "course_a",
                "course_dir": "CourseA",
                "out_name": "01_intro.mp4",
                "url": "https://lms.example.com/a/1",
                "duration_sec": 3600.0,
                "expected_width": 1920,
                "expected_height": 1080,
                "output_subdir": "videos",
            },
            {
                "lesson_key": "course_c_L02",
                "url": "https://lms.example.com/c/2",
                "duration_sec": 0,
            },
        ]
    }
    lessons = mod.build_lessons(raw)
    keys = [x["lesson_key"] for x in lessons]
    # Dated LPT descending first, undated appended in original input order
    assert keys == ["course_a_L01", "course_b_L01", "course_c_L01", "course_c_L02"]

    by_key = {x["lesson_key"]: x for x in lessons}
    assert by_key["course_a_L01"]["video_bps"] == 1_200_000
    assert by_key["course_a_L01"]["audio_bps"] == 128_000
    assert by_key["course_a_L01"]["out_name"] == "01_intro.mp4"
    assert by_key["course_a_L01"]["output_subdir"] == "videos"
    assert len(by_key["course_a_L01"]["qc_timestamps"]) == 5

    assert by_key["course_b_L01"]["video_bps"] == 900_000
    assert by_key["course_b_L01"]["out_name"] == "course_b_L01.mp4"
    assert by_key["course_b_L01"]["stop_before_end_sec"] == 0.8

    assert by_key["course_c_L01"]["duration_sec"] == 0.0
    assert by_key["course_c_L01"]["qc_timestamps"] == []
    assert by_key["course_c_L01"]["course_dir"] == "default"


def test_qc_timestamps_sample_slide_interior_not_transition_boundary():
    slides = [
        {"start_sec": 4.0, "end_sec": 42.0},
        {"start_sec": 42.0, "end_sec": 272.8},
    ]
    ts = mod.select_qc_timestamps(slides, 272.8)
    assert len(ts) == 2
    assert 10.0 <= ts[0] <= 35.0, f"Slide 1 timestamp too close to boundary: {ts}"
    assert 100.0 <= ts[1] <= 240.0, f"Slide 2 timestamp not in interior: {ts}"
    assert mod.select_qc_timestamps(slides, 0.0) == []


def test_build_lessons_rejects_duplicate_key_or_missing_url():
    with pytest.raises(ValueError, match="duplicate"):
        mod.build_lessons([
            {"lesson_key": "k1", "url": "https://lms.example.com/1"},
            {"lesson_key": "k1", "url": "https://lms.example.com/2"},
        ])
    with pytest.raises(ValueError, match="url"):
        mod.build_lessons([{"lesson_key": "k1"}])
    with pytest.raises(ValueError, match="lesson_key"):
        mod.build_lessons([{"url": "https://lms.example.com/1"}])


def test_init_progress_resume_preserves_done_and_retry_states(tmp_path):
    lessons = mod.build_lessons([
        {"lesson_key": "c1_L01", "url": "https://lms.example.com/1", "duration_sec": 600.0},
        {"lesson_key": "c1_L02", "url": "https://lms.example.com/2", "duration_sec": 300.0},
    ])
    prog = tmp_path / "video_progress.json"
    st1 = mod.init_progress_file(str(prog), lessons, resume=True, max_slots=4)
    assert st1["max_slots"] == 4
    st1["lessons"]["c1_L01"]["status"] = "done"
    st1["lessons"]["c1_L01"]["output_path"] = "/out/c1_L01.mp4"
    st1["lessons"]["c1_L02"]["status"] = "retry_pending"
    st1["lessons"]["c1_L02"]["retries"] = 1
    st1["lessons"]["c1_L02"]["error"] = "stall"
    prog.write_text(json.dumps(st1, ensure_ascii=False, indent=2), encoding="utf-8")

    st2 = mod.init_progress_file(str(prog), lessons, resume=True, max_slots=6)
    assert st2["max_slots"] == 4
    assert st2["lessons"]["c1_L01"]["status"] == "done"
    assert st2["lessons"]["c1_L01"]["output_path"] == "/out/c1_L01.mp4"
    assert st2["lessons"]["c1_L02"]["status"] == "retry_pending"
    assert st2["lessons"]["c1_L02"]["retries"] == 1

    st3 = mod.init_progress_file(str(prog), lessons, resume=False, max_slots=6)
    assert st3["max_slots"] == 6
    assert st3["lessons"]["c1_L01"]["status"] == "pending"


def test_cli_initializes_from_example_manifest(tmp_path):
    out_prog = tmp_path / "prog.json"
    example_manifest = ROOT / "examples" / "lessons.example.json"
    r = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "init_queue.py"),
            "--input",
            str(example_manifest),
            "--output",
            str(out_prog),
            "--max-slots",
            "4",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    summary = json.loads(r.stdout.strip())
    assert summary["ok"] is True
    assert summary["count"] == 3
    assert summary["undated_count"] == 1
    saved = json.loads(out_prog.read_text(encoding="utf-8"))
    assert saved["queue_order"] == ["course_a_L01", "course_b_L01", "course_c_L01"]
