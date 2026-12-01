"""Multi-window Chrome launcher and deterministic Win32 3x2 / 2x2 grid tiler."""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import config_loader

TILE_PS1 = SCRIPTS_DIR / "tile_windows.ps1"


def find_chrome_exe(explicit: str | None = None, config_path: str | Path | None = None) -> str:
    """Resolve Chrome executable via explicit arg, env var, config file, standard Windows dirs, or PATH."""
    candidates: list[str] = []
    for raw in (explicit, os.environ.get("CHROME_EXE"), os.environ.get("CAPTURE_CHROME_EXE")):
        if raw:
            candidates.append(raw)

    cfg_chrome = config_loader.load_config(config_path=config_path).get("chrome_exe")
    if cfg_chrome:
        candidates.append(str(cfg_chrome))

    for env_base in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env_base)
        if base:
            candidates.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))

    for cand in candidates:
        if cand and os.path.exists(cand):
            return cand

    for name in ("chrome", "google-chrome", "chromium"):
        hit = shutil.which(name)
        if hit:
            return hit

    raise FileNotFoundError(
        "Chrome executable not found. Pass chrome_exe, set CHROME_EXE, or install Google Chrome."
    )


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def get_working_area() -> tuple[int, int, int, int]:
    """Return (x, y, width, height) of primary display working area in Per-Monitor-V2 DPI pixels."""
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    rect = _RECT()
    SPI_GETWORKAREA = 0x0030
    ok = user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    if not ok:
        raise RuntimeError("SystemParametersInfoW(SPI_GETWORKAREA) failed")
    return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)


def compute_grid(n_slots: int, work_x: int, work_y: int, work_w: int, work_h: int) -> list[dict[str, Any]]:
    """Compute zero-overlap tiling rectangles (3x2 for 6 slots, 2x2 for 4, 2x1 for 2, 1x1 for 1)."""
    if n_slots == 6:
        cols, rows = 3, 2
    elif n_slots == 4:
        cols, rows = 2, 2
    elif n_slots == 2:
        cols, rows = 2, 1
    elif n_slots == 1:
        cols, rows = 1, 1
    else:
        raise ValueError(f"Unsupported n_slots={n_slots}; expected 1, 2, 4, or 6")

    cell_w = work_w // cols
    cell_h = work_h // rows
    rects: list[dict[str, Any]] = []
    idx = 1
    for r in range(rows):
        for c in range(cols):
            rects.append(
                {
                    "slot": idx,
                    "titleTag": f"__CAP_SLOT_{idx}__",
                    "x": work_x + c * cell_w,
                    "y": work_y + r * cell_h,
                    "width": cell_w,
                    "height": cell_h,
                }
            )
            idx += 1
    return rects


def spawn_chrome_window(url: str = "about:blank", chrome_exe: str | None = None) -> None:
    """Spawn a new top-level Chrome window inside the running default authenticated profile."""
    exe = find_chrome_exe(chrome_exe)
    subprocess.Popen([exe, "--new-window", url])


def tile_slots(slots: list[dict[str, Any]]) -> dict[str, Any]:
    """Tile only top-level visible Chrome windows matching each slot's exact titleTag."""
    fd, tmp_path = tempfile.mkstemp(prefix="slots_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(slots, f, ensure_ascii=False)
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(TILE_PS1), "-SlotsJsonFile", tmp_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        out = r.stdout.strip()
        return json.loads(out) if out else {}
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
