import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import window_manager as wm


def _overlaps(a, b):
    return not (
        a["x"] + a["width"] <= b["x"]
        or b["x"] + b["width"] <= a["x"]
        or a["y"] + a["height"] <= b["y"]
        or b["y"] + b["height"] <= a["y"]
    )


def test_find_chrome_exe_honors_env_and_fallback(monkeypatch, tmp_path):
    fake_chrome = tmp_path / "chrome.exe"
    fake_chrome.write_bytes(b"")
    monkeypatch.setenv("CHROME_EXE", str(fake_chrome))
    assert wm.find_chrome_exe() == str(fake_chrome)

    explicit_chrome = tmp_path / "explicit_chrome.exe"
    explicit_chrome.write_bytes(b"")
    assert wm.find_chrome_exe(str(explicit_chrome)) == str(explicit_chrome)

    # Also honors chrome_exe from config_loader when env is unset
    monkeypatch.delenv("CHROME_EXE", raising=False)
    monkeypatch.delenv("CAPTURE_CHROME_EXE", raising=False)
    cfg_chrome = tmp_path / "cfg_chrome.exe"
    cfg_chrome.write_bytes(b"")
    cfg_file = tmp_path / "cfg.json"
    cfg_file.write_text(f'{{"chrome_exe": "{str(cfg_chrome).replace(chr(92), chr(92)*2)}"}}', encoding="utf-8")
    assert wm.find_chrome_exe(config_path=cfg_file) == str(cfg_chrome)


def test_compute_grid_6_and_4_zero_overlap_inside_bounds():
    for n in (6, 4, 2, 1):
        rects = wm.compute_grid(n, 0, 0, 1707, 1019)
        assert len(rects) == n
        assert [r["titleTag"] for r in rects] == [f"__CAP_SLOT_{i}__" for i in range(1, n + 1)]
        for i, r in enumerate(rects):
            assert r["x"] >= 0 and r["y"] >= 0
            assert r["x"] + r["width"] <= 1707 and r["y"] + r["height"] <= 1019
            for j in range(i + 1, n):
                assert not _overlaps(r, rects[j])


def test_get_working_area_returns_positive_bounds():
    x, y, w, h = wm.get_working_area()
    assert w >= 800 and h >= 600


def test_tiler_ignores_non_matching_windows():
    res = wm.tile_slots(
        [{"slot": 99, "titleTag": "__CAP_NONEXISTENT_TEST_99__", "x": 0, "y": 0, "width": 400, "height": 300}]
    )
    assert res["__CAP_NONEXISTENT_TEST_99__"]["found"] is False


def test_tile_ps1_restricts_to_chrome_window_class_and_utf8():
    ps1 = (SCRIPTS_DIR / "tile_windows.ps1").read_text(encoding="utf-8")
    assert "Chrome_WidgetWin_1" in ps1
    assert "OutputEncoding" in ps1 and "UTF8" in ps1
