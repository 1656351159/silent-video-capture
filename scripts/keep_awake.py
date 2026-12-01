"""Keep Windows system and display awake (ES_DISPLAY_REQUIRED) while capture runs."""
from __future__ import annotations

import ctypes
import os
import sys
import time

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python scripts/keep_awake.py <stop_file> [max_seconds]", file=sys.stderr)
        sys.exit(2)
    stop_file = sys.argv[1]
    max_s = float(sys.argv[2]) if len(sys.argv) > 2 else 16 * 3600
    if os.path.exists(stop_file):
        os.remove(stop_file)
    ctypes.windll.kernel32.SetThreadExecutionState(
        ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
    )
    t0 = time.time()
    try:
        while not os.path.exists(stop_file) and (time.time() - t0) < max_s:
            time.sleep(0.25)
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)


if __name__ == "__main__":
    main()
