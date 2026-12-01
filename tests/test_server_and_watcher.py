import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import capture_server as srv_mod
import wait_next_event as watch_mod

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_post(url: str, data: bytes, content_type: str = "application/json"):
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": content_type})
    with _OPENER.open(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _http_get(url: str):
    with _OPENER.open(url, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _make_progress(path: Path) -> Path:
    data = {
        "created_at": "2026-01-01T00:00:00",
        "max_slots": 6,
        "queue_order": ["course_a_L01", "course_a_L02", "course_a_L03"],
        "lessons": {
            "course_a_L01": {
                "lesson_key": "course_a_L01",
                "course": "course_a",
                "course_dir": "CourseA",
                "out_name": "01_test.mp4",
                "url": "https://lms.example.com/a/1",
                "duration_sec": 100.0,
                "video_bps": 1_200_000,
                "qc_timestamps": [10.0, 50.0, 90.0],
                "is_ppt": True,
                "stop_before_end_sec": 0.0,
                "status": "pending",
                "retries": 0,
                "output_path": None,
                "overflow": False,
                "error": None,
            },
            "course_a_L02": {
                "lesson_key": "course_a_L02",
                "course": "course_a",
                "course_dir": "CourseA",
                "out_name": "02_test.mp4",
                "url": "https://lms.example.com/a/2",
                "duration_sec": 100.0,
                "video_bps": 1_200_000,
                "qc_timestamps": [10.0, 50.0, 90.0],
                "is_ppt": True,
                "stop_before_end_sec": 0.0,
                "status": "pending",
                "retries": 0,
                "output_path": None,
                "overflow": False,
                "error": None,
            },
            "course_a_L03": {
                "lesson_key": "course_a_L03",
                "course": "course_a",
                "course_dir": "CourseA",
                "out_name": "03_undated.mp4",
                "url": "https://lms.example.com/a/3",
                "duration_sec": 0.0,
                "video_bps": 900_000,
                "qc_timestamps": [],
                "is_ppt": False,
                "stop_before_end_sec": 0.8,
                "status": "pending",
                "retries": 0,
                "output_path": None,
                "overflow": False,
                "error": None,
            },
        },
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _start_test_server(tmp_path: Path, finalize_fn=None, cors_origins=None, forbidden_path_segments=None):
    prog = _make_progress(tmp_path / "video_progress.json")
    cs = srv_mod.CaptureServer(
        host="127.0.0.1",
        port=0,
        allowed_roots=[str(tmp_path)],
        progress_path=str(prog),
        finalize_fn=finalize_fn,
        cors_origins=cors_origins or ["https://lms.example.com"],
        forbidden_path_segments=forbidden_path_segments or ["protected_vault"],
        primary_root=str(tmp_path / "primary"),
    )
    t = threading.Thread(target=cs.serve_forever, daemon=True)
    t.start()
    base_url = f"http://127.0.0.1:{cs.server_port}"
    return cs, base_url, prog


def test_chunk_wb_overwrites_stale_partial_and_ab_appends(tmp_path):
    cs, base_url, _ = _start_test_server(tmp_path)
    try:
        target = tmp_path / "staging" / "course_a_L01.webm"
        q_wb = urllib.parse.urlencode({"path": str(target), "mode": "wb"})
        q_ab = urllib.parse.urlencode({"path": str(target), "mode": "ab"})

        st, _ = _http_post(f"{base_url}/?{q_wb}", b"STALE_OLD_DATA", "application/octet-stream")
        assert st == 200
        st, _ = _http_post(f"{base_url}/?{q_wb}", b"NEW1", "application/octet-stream")
        assert st == 200
        st, _ = _http_post(f"{base_url}/?{q_ab}", b"NEW2", "application/octet-stream")
        assert st == 200
        assert target.read_bytes() == b"NEW1NEW2"

        outside = tmp_path.parent / "outside_evil.bin"
        bad_q = urllib.parse.urlencode({"path": str(outside), "mode": "wb"})
        try:
            _http_post(f"{base_url}/?{bad_q}", b"x", "application/octet-stream")
            assert False, "expected HTTP 400"
        except urllib.error.HTTPError as e:
            assert e.code == 400
    finally:
        cs.shutdown()
        cs.server_close()


def test_heartbeat_detects_stall_freeze_auth_expired_and_lost(tmp_path):
    cs, base_url, _ = _start_test_server(tmp_path)
    try:
        _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": str(tmp_path / "a.webm")}).encode())
        _http_post(
            f"{base_url}/heartbeat",
            json.dumps({"slot": 1, "lesson_key": "course_a_L01", "cur": 5.0, "dur": 100.0, "bytesSent": 100, "totalVideoFrames": 50, "droppedFrames": 0, "videoWidth": 1920, "videoHeight": 1080, "authOk": False}).encode(),
        )
        ev = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=2.0)
        assert ev["reason"] == "auth_expired"
        assert ev["slot"] == 1

        _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": str(tmp_path / "a.webm")}).encode())
        _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 2, "lesson_key": "course_a_L02", "staging_path": str(tmp_path / "b.webm")}).encode())
        hb2 = {"slot": 2, "lesson_key": "course_a_L02", "cur": 12.0, "dur": 100.0, "bytesSent": 100, "totalVideoFrames": 120, "droppedFrames": 0, "videoWidth": 1920, "videoHeight": 1080, "authOk": True}
        _http_post(f"{base_url}/heartbeat", json.dumps(hb2).encode())
        time.sleep(0.25)
        _http_post(f"{base_url}/heartbeat", json.dumps(hb2).encode())
        ev2 = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=2.0, stall_sec=0.2, freeze_sec=0.2, lost_sec=10.0)
        assert ev2["reason"] in ("stall", "freeze")
        assert ev2["slot"] == 2

        time.sleep(0.25)
        ev3 = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=2.0, stall_sec=10.0, freeze_sec=10.0, lost_sec=0.2)
        assert ev3["reason"] == "heartbeat_lost"
    finally:
        cs.shutdown()
        cs.server_close()


def test_done_triggers_async_finalize_and_updates_progress_and_watcher(tmp_path):
    def fake_finalize(webm_path, lesson, recorded_width, recorded_height, **kwargs):
        return {
            "ok": True,
            "output_path": str(tmp_path / "primary" / "CourseA" / "01_test.mp4"),
            "overflow": False,
            "size_mb": 12.3,
            "metrics": {"width": recorded_width, "height": recorded_height},
            "errors": [],
            "raw_deleted": True,
        }

    cs, base_url, prog = _start_test_server(tmp_path, finalize_fn=fake_finalize)
    try:
        _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": str(tmp_path / "a.webm")}).encode())
        _http_post(
            f"{base_url}/done",
            json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": str(tmp_path / "a.webm"), "videoWidth": 1920, "videoHeight": 1080}).encode(),
        )
        ev = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=3.0)
        assert ev["reason"] == "remux_done"
        assert ev["event"]["lesson_key"] == "course_a_L01"
        saved = json.loads(prog.read_text(encoding="utf-8"))
        assert saved["lessons"]["course_a_L01"]["status"] == "done"
        assert saved["lessons"]["course_a_L01"]["output_path"].endswith("01_test.mp4")

        _http_post(f"{base_url}/ack", json.dumps({"event_id": ev["event"]["id"]}).encode())
        _, st = _http_get(f"{base_url}/status")
        assert len(st["events"]) == 0
        assert "staging_free_gb" in st["disk"] and "primary_free_gb" in st["disk"]
    finally:
        cs.shutdown()
        cs.server_close()


def test_done_forwards_video_duration_for_undated_lesson(tmp_path):
    seen = {}

    def spy_finalize(webm_path, lesson, recorded_width, recorded_height, **kwargs):
        seen["recorded_duration"] = kwargs.get("recorded_duration")
        seen["lesson_dur"] = lesson.get("duration_sec")
        return {
            "ok": True,
            "output_path": str(tmp_path / "primary" / "03_undated.mp4"),
            "overflow": False,
            "size_mb": 5.0,
            "metrics": {},
            "errors": [],
            "raw_deleted": True,
        }

    cs, base_url, _ = _start_test_server(tmp_path, finalize_fn=spy_finalize)
    try:
        staging = str(tmp_path / "u.webm")
        _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 1, "lesson_key": "course_a_L03", "staging_path": staging}).encode())
        _http_post(
            f"{base_url}/done",
            json.dumps({
                "slot": 1,
                "lesson_key": "course_a_L03",
                "staging_path": staging,
                "videoWidth": 1280,
                "videoHeight": 720,
                "videoDuration": 456.5,
            }).encode(),
        )
        ev = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=3.0)
        assert ev["reason"] == "remux_done"
        assert seen["lesson_dur"] == 0.0
        assert seen["recorded_duration"] == 456.5
    finally:
        cs.shutdown()
        cs.server_close()


def test_watcher_exits_on_periodic_timeout(tmp_path):
    cs, base_url, _ = _start_test_server(tmp_path)
    try:
        ev = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=0.25)
        assert ev["reason"] == "periodic_check"
    finally:
        cs.shutdown()
        cs.server_close()


def test_keep_awake_exits_on_stop_file(tmp_path):
    script = SCRIPTS_DIR / "keep_awake.py"
    src = script.read_text(encoding="utf-8")
    assert "0x00000002" in src or "ES_DISPLAY_REQUIRED" in src
    stop_file = tmp_path / "stop.flag"
    proc = subprocess.Popen([sys.executable, str(script), str(stop_file), "10"])
    time.sleep(0.3)
    stop_file.write_text("stop", encoding="utf-8")
    rc = proc.wait(timeout=8)
    assert rc == 0


def test_security_blocks_forbidden_segments_foreign_cors_and_bad_done_staging(tmp_path):
    cs, base_url, _ = _start_test_server(
        tmp_path,
        cors_origins=["https://lms.example.com"],
        forbidden_path_segments=["protected_vault"],
    )
    try:
        assert cs.safe_path(str(tmp_path / "protected_vault" / "note.md")) is None
        assert cs.safe_path(str(tmp_path / "staging" / "ok.webm")) is not None

        req = urllib.request.Request(f"{base_url}/status", headers={"Origin": "https://evil.example.org"})
        with _OPENER.open(req, timeout=5) as resp:
            aco = resp.headers.get("Access-Control-Allow-Origin", "")
            assert aco != "https://evil.example.org"
            assert aco != "*"

        req_ok = urllib.request.Request(f"{base_url}/status", headers={"Origin": "https://lms.example.com"})
        with _OPENER.open(req_ok, timeout=5) as resp:
            assert resp.headers.get("Access-Control-Allow-Origin") == "https://lms.example.com"

        try:
            _http_post(
                f"{base_url}/done",
                json.dumps({
                    "slot": 1,
                    "lesson_key": "course_a_L01",
                    "staging_path": str(tmp_path.parent / "evil.webm"),
                    "videoWidth": 1920,
                    "videoHeight": 1080,
                }).encode(),
            )
            assert False, "expected HTTP 400 for unsafe staging_path on /done"
        except urllib.error.HTTPError as e:
            assert e.code == 400
    finally:
        cs.shutdown()
        cs.server_close()


def test_done_with_upload_error_fails_without_calling_finalize_and_retries_twice(tmp_path):
    called = []

    def spy_finalize(*args, **kwargs):
        called.append(args)
        return {"ok": True}

    cs, base_url, prog = _start_test_server(tmp_path, finalize_fn=spy_finalize)
    try:
        staging = str(tmp_path / "a.webm")
        for attempt, expected_status in [(1, "retry_pending"), (2, "retry_pending"), (3, "failed")]:
            _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": staging}).encode())
            _http_post(
                f"{base_url}/done",
                json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": staging, "videoWidth": 1920, "videoHeight": 1080, "error": "chunk 4 failed"}).encode(),
            )
            ev = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=2.0)
            assert ev["reason"] == "remux_failed"
            _http_post(f"{base_url}/ack", json.dumps({"event_id": ev["event"]["id"]}).encode())
            saved = json.loads(prog.read_text(encoding="utf-8"))
            assert saved["lessons"]["course_a_L01"]["status"] == expected_status
            assert saved["lessons"]["course_a_L01"]["retries"] == attempt
        assert len(called) == 0
    finally:
        cs.shutdown()
        cs.server_close()


def test_late_heartbeat_ignored_after_done_or_reassignment_and_slot_release_clears_loop(tmp_path):
    gate = threading.Event()

    def slow_finalize(*args, **kwargs):
        gate.wait(timeout=2.0)
        return {"ok": True, "output_path": str(tmp_path / "out.mp4"), "overflow": False, "size_mb": 1.0, "metrics": {}, "errors": [], "raw_deleted": True}

    cs, base_url, prog = _start_test_server(tmp_path, finalize_fn=slow_finalize)
    try:
        staging = str(tmp_path / "a.webm")
        _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": staging}).encode())
        _http_post(f"{base_url}/done", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": staging, "videoWidth": 1920, "videoHeight": 1080}).encode())
        _, hb_res = _http_post(f"{base_url}/heartbeat", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "cur": 99.0, "dur": 100.0, "totalVideoFrames": 1000, "authOk": True}).encode())
        assert hb_res.get("ignored") is True
        _, st = _http_get(f"{base_url}/status")
        assert st["slots"]["1"]["state"] == "finalizing"
        gate.set()

        ev = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=3.0)
        assert ev["reason"] == "remux_done"
        _http_post(f"{base_url}/ack", json.dumps({"event_id": ev["event"]["id"]}).encode())

        _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 1, "lesson_key": "course_a_L02", "staging_path": str(tmp_path / "b.webm")}).encode())
        _, hb_stale = _http_post(f"{base_url}/heartbeat", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "cur": 100.0, "dur": 100.0, "totalVideoFrames": 1000, "authOk": True}).encode())
        assert hb_stale.get("ignored") is True
        _, st2 = _http_get(f"{base_url}/status")
        assert st2["slots"]["1"]["lesson_key"] == "course_a_L02"

        _http_post(f"{base_url}/heartbeat", json.dumps({"slot": 1, "lesson_key": "course_a_L02", "cur": 5.0, "dur": 100.0, "totalVideoFrames": 50, "authOk": True, "error": "boom"}).encode())
        ev_err = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=1.0)
        assert ev_err["reason"] == "slot_error"
        _http_post(f"{base_url}/slot_release", json.dumps({"slot": 1, "mark_retry": True, "error": "boom"}).encode())
        ev_after = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=0.25)
        assert ev_after["reason"] == "periodic_check"
        saved = json.loads(prog.read_text(encoding="utf-8"))
        assert saved["lessons"]["course_a_L02"]["status"] == "retry_pending"
        assert saved["lessons"]["course_a_L02"]["retries"] == 1
    finally:
        gate.set()
        cs.shutdown()
        cs.server_close()


def test_watcher_finalizing_timeout_and_all_done(tmp_path):
    gate = threading.Event()

    def hang_finalize(*args, **kwargs):
        gate.wait(timeout=3.0)
        return {"ok": True, "output_path": str(tmp_path / "out.mp4"), "overflow": False, "size_mb": 1.0, "metrics": {}, "errors": [], "raw_deleted": True}

    cs, base_url, prog = _start_test_server(tmp_path, finalize_fn=hang_finalize)
    try:
        staging = str(tmp_path / "a.webm")
        _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": staging}).encode())
        _http_post(f"{base_url}/done", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": staging, "videoWidth": 1920, "videoHeight": 1080}).encode())
        ev_fin = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=1.5, finalize_sec=0.2)
        assert ev_fin["reason"] == "finalizing_timeout"
        gate.set()

        ev_done = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=2.0)
        _http_post(f"{base_url}/ack", json.dumps({"event_id": ev_done["event"]["id"]}).encode())
        data = json.loads(prog.read_text(encoding="utf-8"))
        for v in data["lessons"].values():
            v["status"] = "done"
        prog.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        ev_all = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.05, max_wait_sec=1.0)
        assert ev_all["reason"] == "all_done"
    finally:
        gate.set()
        cs.shutdown()
        cs.server_close()


def test_ops_cli_status_assign_ack_and_release(tmp_path):
    cs, base_url, prog = _start_test_server(tmp_path)
    staging_dir = tmp_path / "staging"
    slots_map = tmp_path / "slot_pages.json"
    slots_map.write_text(json.dumps({"1": 10}), encoding="utf-8")
    ops_script = str(SCRIPTS_DIR / "ops.py")
    common = ["--server", base_url, "--progress", str(prog), "--staging-dir", str(staging_dir), "--slots-map", str(slots_map)]
    try:
        r_assign = subprocess.run([sys.executable, ops_script, *common, "assign", "1", "course_a_L01"], capture_output=True, text=True, check=True)
        assert json.loads(r_assign.stdout)["ok"] is True

        r_status = subprocess.run([sys.executable, ops_script, *common, "status"], capture_output=True, text=True, check=True)
        assert "SLOT 1 (page 10): course_a_L01" in r_status.stdout
        assert "NEXT_PENDING:" in r_status.stdout

        r_rel = subprocess.run([sys.executable, ops_script, *common, "release", "1", "retry", "manual_reset"], capture_output=True, text=True, check=True)
        assert json.loads(r_rel.stdout)["ok"] is True
        saved = json.loads(prog.read_text(encoding="utf-8"))
        assert saved["lessons"]["course_a_L01"]["status"] == "retry_pending"
    finally:
        cs.shutdown()
        cs.server_close()


def test_e2e_chunk_upload_real_remux_and_watcher(tmp_path):
    import finish_video as fv
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    from test_finish_video import _make_webm

    src_webm = tmp_path / "src.webm"
    _make_webm(src_webm, "testsrc2=size=640x360:rate=15", "sine=frequency=440:sample_rate=48000", dur=10)
    raw_bytes = src_webm.read_bytes()
    mid = len(raw_bytes) // 2

    primary = tmp_path / "primary"
    overflow = tmp_path / "overflow"
    prog = tmp_path / "video_progress.json"
    prog.write_text(json.dumps({
        "created_at": "2026-01-01T00:00:00",
        "max_slots": 6,
        "queue_order": ["course_a_L01"],
        "lessons": {
            "course_a_L01": {
                "lesson_key": "course_a_L01", "course": "course_a", "course_dir": "CourseA",
                "out_name": "01_e2e.mp4", "duration_sec": 0.0,
                "qc_timestamps": [], "is_ppt": False,
                "status": "pending", "retries": 0, "output_path": None, "overflow": False, "error": None,
            }
        }
    }), encoding="utf-8")

    cs = srv_mod.CaptureServer(
        host="127.0.0.1", port=0, allowed_roots=[str(tmp_path)], progress_path=str(prog),
        primary_root=str(primary), overflow_root=str(overflow),
        finalize_fn=lambda wp, lesson, recorded_width, recorded_height, **kw: fv.finalize_lesson(
            wp, lesson, recorded_width, recorded_height,
            primary_root=str(primary), overflow_root=str(overflow),
            min_size_bytes=50_000, disk_free_fn=lambda _: 20 * 1024**3, **kw
        ),
    )
    threading.Thread(target=cs.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{cs.server_port}"
    try:
        staging = tmp_path / "staging" / "course_a_L01.webm"
        _http_post(f"{base_url}/slot_assign", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": str(staging)}).encode())
        _http_post(f"{base_url}/?{urllib.parse.urlencode({'path': str(staging), 'mode': 'wb'})}", raw_bytes[:mid], "application/octet-stream")
        _http_post(f"{base_url}/?{urllib.parse.urlencode({'path': str(staging), 'mode': 'ab'})}", raw_bytes[mid:], "application/octet-stream")
        _http_post(f"{base_url}/done", json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": str(staging), "videoWidth": 640, "videoHeight": 360, "videoDuration": 10.0}).encode())
        ev = watch_mod.wait_for_event(f"{base_url}/status", interval_sec=0.1, max_wait_sec=15.0)
        assert ev["reason"] == "remux_done", ev
        assert Path(ev["event"]["result"]["output_path"]).exists()
        assert not staging.exists()
    finally:
        cs.shutdown()
        cs.server_close()


def test_post_rejects_disallowed_origin_csrf_and_unsafe_slot_assign_and_drive_root_safe_path(tmp_path):
    cs, base_url, _ = _start_test_server(tmp_path, cors_origins=["https://lms.example.com"])
    try:
        # 1) Cross-origin simple POST from disallowed Origin must be rejected with 403 and no PNA header
        req_csrf = urllib.request.Request(
            f"{base_url}/ack",
            data=json.dumps({"event_id": 1}).encode(),
            method="POST",
            headers={"Origin": "https://evil.example.org", "Content-Type": "text/plain"},
        )
        try:
            _OPENER.open(req_csrf, timeout=5)
            assert False, "expected HTTP 403 for disallowed Origin POST"
        except urllib.error.HTTPError as e:
            assert e.code == 403
            assert e.headers.get("Access-Control-Allow-Private-Network") is None

        # 2) /slot_assign with staging_path outside allowed_roots must return HTTP 400
        try:
            _http_post(
                f"{base_url}/slot_assign",
                json.dumps({"slot": 1, "lesson_key": "course_a_L01", "staging_path": str(tmp_path.parent / "escape.webm")}).encode(),
            )
            assert False, "expected HTTP 400 for unsafe staging_path on /slot_assign"
        except urllib.error.HTTPError as e:
            assert e.code == 400

        # 3) Drive root allowed_root (e.g. C:\ or /) must accept child paths
        drive_root = Path(tmp_path).anchor
        cs_root = srv_mod.CaptureServer(host="127.0.0.1", port=0, allowed_roots=[drive_root], staging_dir=str(tmp_path))
        try:
            assert cs_root.safe_path(str(tmp_path / "child.webm")) is not None
        finally:
            cs_root.server_close()
    finally:
        cs.shutdown()
        cs.server_close()
