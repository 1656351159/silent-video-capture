import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import finish_video as fv


def _make_webm(path: Path, video_filter: str, audio_filter: str, dur: int = 10) -> None:
    ffmpeg_bin = fv.resolve_ffmpeg()
    cmd = [
        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", video_filter,
        "-f", "lavfi", "-i", audio_filter,
        "-t", str(dur),
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "libopus", "-b:a", "64k",
        "-f", "matroska", str(path),
    ]
    subprocess.run(cmd, check=True)


def _lesson_stub(duration_sec: float = 10.0, qc_ts=None, is_ppt: bool = False):
    return {
        "lesson_key": "course_a_L01",
        "course": "course_a",
        "course_dir": "CourseA",
        "out_name": "01_sample.mp4",
        "duration_sec": duration_sec,
        "qc_timestamps": [1.0, 3.0, 5.0, 7.0, 9.0] if qc_ts is None else qc_ts,
        "is_ppt": is_ppt,
    }


def test_resolve_ffmpeg_finds_working_binary(monkeypatch, tmp_path):
    found = fv.resolve_ffmpeg()
    assert found and Path(found).exists()

    fake = tmp_path / "custom_ffmpeg.exe"
    fake.write_bytes(b"")
    monkeypatch.setenv("FFMPEG_PATH", str(fake))
    assert fv.resolve_ffmpeg() == str(fake)


def test_remux_and_verify_passes_normal_dynamic_video(tmp_path):
    webm = tmp_path / "normal.webm"
    _make_webm(webm, "testsrc2=size=640x360:rate=15", "sine=frequency=440:sample_rate=48000", dur=10)
    primary = tmp_path / "primary"
    overflow = tmp_path / "overflow"
    res = fv.finalize_lesson(
        str(webm),
        _lesson_stub(10.0),
        recorded_width=640,
        recorded_height=360,
        primary_root=str(primary),
        overflow_root=str(overflow),
        video_subdir="videos",
        min_free_gb=3.0,
        min_size_bytes=50_000,
        disk_free_fn=lambda _: 20 * 1024**3,
        heartbeat_monotonic=True,
    )
    assert res["ok"] is True, res
    assert res["overflow"] is False
    assert res["raw_deleted"] is True
    assert not webm.exists()
    out_p = Path(res["output_path"])
    assert out_p.exists()
    assert out_p == primary / "CourseA" / "videos" / "01_sample.mp4"
    assert res["metrics"]["width"] == 640
    assert res["metrics"]["height"] == 360
    assert res["metrics"]["diff_pct"] <= 2.0
    assert res["metrics"]["mean_db"] > -60.0


def test_qc_passes_static_ppt_stretch_and_rejects_frozen_or_black(tmp_path):
    ffmpeg_bin = fv.resolve_ffmpeg()
    ppt_webm = tmp_path / "ppt2slide.webm"
    cmd = [
        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=red:s=640x360:r=15:d=6",
        "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=15:d=4",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:d=10",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
        "-map", "[v]", "-map", "2:a",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "libopus", "-b:a", "64k",
        "-f", "matroska", str(ppt_webm),
    ]
    subprocess.run(cmd, check=True)
    ppt_mp4 = tmp_path / "ppt2slide.mp4"
    fv.remux_webm_to_mp4(str(ppt_webm), str(ppt_mp4))
    res_ppt = fv.verify_mp4(
        str(ppt_mp4),
        expected_duration=10.0,
        expected_width=640,
        expected_height=360,
        qc_timestamps=[1.0, 3.0, 5.0, 7.5, 9.0],
        is_ppt=True,
        min_size_bytes=20_000,
    )
    assert res_ppt["ok"] is True, res_ppt

    black_webm = tmp_path / "black.webm"
    _make_webm(black_webm, "color=c=black:s=640x360:r=15", "sine=frequency=440:sample_rate=48000", dur=10)
    black_mp4 = tmp_path / "black.mp4"
    fv.remux_webm_to_mp4(str(black_webm), str(black_mp4))
    res_black = fv.verify_mp4(
        str(black_mp4), 10.0, 640, 360, [1.0, 3.0, 5.0, 7.0, 9.0], is_ppt=False, min_size_bytes=10_000
    )
    assert res_black["ok"] is False
    assert "black" in " ".join(res_black["errors"]).lower()

    gray_webm = tmp_path / "gray.webm"
    _make_webm(gray_webm, "color=c=gray:s=640x360:r=15", "sine=frequency=440:sample_rate=48000", dur=10)
    gray_mp4 = tmp_path / "gray.mp4"
    fv.remux_webm_to_mp4(str(gray_webm), str(gray_mp4))
    res_gray = fv.verify_mp4(
        str(gray_mp4), 10.0, 640, 360, [1.0, 3.0, 5.0, 7.0, 9.0], is_ppt=False, min_size_bytes=10_000
    )
    assert res_gray["ok"] is False
    assert "frozen" in " ".join(res_gray["errors"]).lower()


def test_qc_rejects_silent_audio_and_truncated_duration(tmp_path):
    silent_webm = tmp_path / "silent.webm"
    _make_webm(silent_webm, "testsrc2=size=640x360:rate=15", "anullsrc=r=48000:cl=stereo", dur=10)
    silent_mp4 = tmp_path / "silent.mp4"
    fv.remux_webm_to_mp4(str(silent_webm), str(silent_mp4))
    res_silent = fv.verify_mp4(
        str(silent_mp4), 10.0, 640, 360, [1.0, 3.0, 5.0, 7.0, 9.0], is_ppt=False, min_size_bytes=20_000
    )
    assert res_silent["ok"] is False
    assert "audio" in " ".join(res_silent["errors"]).lower()

    res_trunc = fv.verify_mp4(
        str(silent_mp4), 20.0, 640, 360, [1.0, 3.0, 5.0, 7.0, 9.0], is_ppt=False, min_size_bytes=20_000
    )
    assert res_trunc["ok"] is False
    assert "duration" in " ".join(res_trunc["errors"]).lower()


def test_disk_overflow_routes_to_overflow_and_keeps_raw_on_failure(tmp_path):
    webm = tmp_path / "overflow_ok.webm"
    _make_webm(webm, "testsrc2=size=640x360:rate=15", "sine=frequency=440:sample_rate=48000", dur=10)
    primary = tmp_path / "primary"
    overflow = tmp_path / "overflow"
    res = fv.finalize_lesson(
        str(webm),
        _lesson_stub(10.0),
        recorded_width=640,
        recorded_height=360,
        primary_root=str(primary),
        overflow_root=str(overflow),
        min_free_gb=3.0,
        min_size_bytes=50_000,
        disk_free_fn=lambda _: 1 * 1024**3,
    )
    assert res["ok"] is True, res
    assert res["overflow"] is True
    assert str(res["output_path"]).startswith(str(overflow))
    assert Path(res["output_path"]).exists()
    assert res["raw_deleted"] is True

    bad_webm = tmp_path / "bad_black.webm"
    _make_webm(bad_webm, "color=c=black:s=640x360:r=15", "sine=frequency=440:sample_rate=48000", dur=10)
    res_bad = fv.finalize_lesson(
        str(bad_webm),
        _lesson_stub(10.0),
        recorded_width=640,
        recorded_height=360,
        primary_root=str(primary),
        overflow_root=str(overflow),
        min_size_bytes=10_000,
        disk_free_fn=lambda _: 20 * 1024**3,
    )
    assert res_bad["ok"] is False
    assert res_bad["raw_deleted"] is False
    assert bad_webm.exists()


def test_qc_rejects_non_monotonic_heartbeat_and_resolution_mismatch(tmp_path):
    webm = tmp_path / "ok.webm"
    _make_webm(webm, "testsrc2=size=640x360:rate=15", "sine=frequency=440:sample_rate=48000", dur=10)
    mp4 = tmp_path / "ok.mp4"
    fv.remux_webm_to_mp4(str(webm), str(mp4))
    res_mono = fv.verify_mp4(
        str(mp4), 10.0, 640, 360, [1.0, 3.0, 5.0, 7.0, 9.0],
        is_ppt=False, min_size_bytes=20_000, heartbeat_monotonic=False,
    )
    assert res_mono["ok"] is False
    assert "frames" in " ".join(res_mono["errors"]).lower()

    res_res = fv.verify_mp4(
        str(mp4), 10.0, 1920, 1080, [1.0, 3.0, 5.0, 7.0, 9.0],
        is_ppt=False, min_size_bytes=20_000, heartbeat_monotonic=True,
    )
    assert res_res["ok"] is False
    assert "resolution" in " ".join(res_res["errors"]).lower()


def test_finalize_handles_primary_move_oserror_fallback_and_delete_lock(tmp_path, monkeypatch):
    webm = tmp_path / "move_fail.webm"
    _make_webm(webm, "testsrc2=size=640x360:rate=15", "sine=frequency=440:sample_rate=48000", dur=10)
    primary = tmp_path / "primary"
    overflow = tmp_path / "overflow"
    orig_move = fv.shutil.move
    orig_remove = fv.os.remove

    def flaky_move(src, dst):
        if str(dst).startswith(str(primary)):
            raise OSError("Simulated ENOSPC on primary drive")
        return orig_move(src, dst)

    def locked_remove(p):
        if str(p) == str(webm):
            raise PermissionError("Simulated AV file lock on raw webm")
        return orig_remove(p)

    monkeypatch.setattr(fv.shutil, "move", flaky_move)
    monkeypatch.setattr(fv.os, "remove", locked_remove)
    res = fv.finalize_lesson(
        str(webm),
        _lesson_stub(10.0),
        recorded_width=640,
        recorded_height=360,
        primary_root=str(primary),
        overflow_root=str(overflow),
        min_free_gb=3.0,
        min_size_bytes=50_000,
        disk_free_fn=lambda _: 20 * 1024**3,
    )
    assert res["ok"] is True, res
    assert res["overflow"] is True
    assert str(res["output_path"]).startswith(str(overflow))
    assert res["raw_deleted"] is False


def test_undated_lesson_uses_recorded_duration_and_rejects_zero_duration(tmp_path):
    webm = tmp_path / "undated.webm"
    _make_webm(webm, "testsrc2=size=640x360:rate=15", "sine=frequency=440:sample_rate=48000", dur=10)
    primary = tmp_path / "primary"

    # Both lesson duration and recorded_duration == 0 -> clean missing_duration failure
    res_zero = fv.finalize_lesson(
        str(webm),
        _lesson_stub(duration_sec=0.0, qc_ts=[]),
        recorded_width=640,
        recorded_height=360,
        primary_root=str(primary),
        min_size_bytes=50_000,
        disk_free_fn=lambda _: 20 * 1024**3,
        recorded_duration=0.0,
    )
    assert res_zero["ok"] is False
    assert "missing_duration" in " ".join(res_zero["errors"]).lower()
    assert webm.exists()

    # Fallback to recorded_duration=10.0 -> passes with auto-generated timestamps
    res_ok = fv.finalize_lesson(
        str(webm),
        _lesson_stub(duration_sec=0.0, qc_ts=[]),
        recorded_width=640,
        recorded_height=360,
        primary_root=str(primary),
        min_size_bytes=50_000,
        disk_free_fn=lambda _: 20 * 1024**3,
        recorded_duration=10.0,
    )
    assert res_ok["ok"] is True, res_ok
    assert Path(res_ok["output_path"]).exists()


def test_low_primary_disk_without_overflow_root_fails_cleanly_and_keeps_raw(tmp_path):
    webm = tmp_path / "no_overflow.webm"
    _make_webm(webm, "testsrc2=size=640x360:rate=15", "sine=frequency=440:sample_rate=48000", dur=10)
    primary = tmp_path / "primary"
    res = fv.finalize_lesson(
        str(webm),
        _lesson_stub(10.0),
        recorded_width=640,
        recorded_height=360,
        primary_root=str(primary),
        overflow_root=None,
        min_free_gb=3.0,
        min_size_bytes=50_000,
        disk_free_fn=lambda _: 1 * 1024**3,
    )
    assert res["ok"] is False
    assert "overflow_root" in " ".join(res["errors"]).lower()
    assert res["raw_deleted"] is False
    assert webm.exists()


def test_finalize_blocks_forbidden_path_segments_on_output(tmp_path):
    webm = tmp_path / "forbid_out.webm"
    _make_webm(webm, "testsrc2=size=640x360:rate=15", "sine=frequency=440:sample_rate=48000", dur=10)
    primary = tmp_path / "ProtectedVault" / "archive"
    res = fv.finalize_lesson(
        str(webm),
        _lesson_stub(10.0),
        recorded_width=640,
        recorded_height=360,
        primary_root=str(primary),
        overflow_root=None,
        min_size_bytes=50_000,
        disk_free_fn=lambda _: 20 * 1024**3,
        forbidden_path_segments=["protectedvault"],
    )
    assert res["ok"] is False
    assert "forbidden" in " ".join(res["errors"]).lower()
    assert res["raw_deleted"] is False
    assert webm.exists()
