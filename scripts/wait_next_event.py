"""Zero-token local event watcher exiting immediately on completion, stall, freeze, or beat."""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import config_loader

_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def wait_for_event(
    status_url: str = "http://127.0.0.1:18765/status",
    interval_sec: float = 5.0,
    max_wait_sec: float = 1800.0,
    stall_sec: float = 120.0,
    freeze_sec: float = 60.0,
    lost_sec: float = 90.0,
    finalize_sec: float = 360.0,
    min_free_gb: float = 5.0,
) -> dict[str, Any]:
    t0 = time.time()
    while True:
        try:
            with _LOCAL_OPENER.open(status_url, timeout=5) as resp:
                st = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            return {"reason": "server_unreachable", "error": str(exc)}

        events = st.get("events") or []
        if events:
            ev = events[0]
            return {"reason": ev["type"], "event": ev, "summary": st.get("summary"), "disk": st.get("disk")}

        now = float(st.get("now", time.time()))
        disk = st.get("disk") or {}
        staging_free = disk.get("staging_free_gb", disk.get("c_free_gb", 999.0))
        if staging_free >= 0 and staging_free < min_free_gb:
            return {"reason": "disk_low", "disk": disk, "summary": st.get("summary")}

        slots = st.get("slots") or {}
        active_count = 0
        for sid, s in slots.items():
            state = s.get("state")
            if state not in ("assigned", "recording", "finalizing"):
                continue
            active_count += 1
            slot_num = int(s.get("slot", sid))
            if s.get("auth_ok") is False:
                return {"reason": "auth_expired", "slot": slot_num, "slot_state": s}
            if s.get("error"):
                return {"reason": "slot_error", "slot": slot_num, "slot_state": s}
            if state == "recording":
                if (now - float(s.get("last_heartbeat_at", now))) >= lost_sec:
                    return {"reason": "heartbeat_lost", "slot": slot_num, "slot_state": s}
                if (now - float(s.get("last_frames_advance_at", now))) >= freeze_sec:
                    return {"reason": "freeze", "slot": slot_num, "slot_state": s}
                if (now - float(s.get("last_cur_advance_at", now))) >= stall_sec:
                    return {"reason": "stall", "slot": slot_num, "slot_state": s}
            elif state == "assigned":
                if (now - float(s.get("assigned_at", now))) >= lost_sec:
                    return {"reason": "heartbeat_lost", "slot": slot_num, "slot_state": s}
            elif state == "finalizing":
                fin_at = float(s.get("finalizing_at") or s.get("last_heartbeat_at") or now)
                if (now - fin_at) >= finalize_sec:
                    return {"reason": "finalizing_timeout", "slot": slot_num, "slot_state": s}

        summary = st.get("summary") or {}
        total_finished = int(summary.get("done", 0)) + int(summary.get("failed", 0))
        if (
            active_count == 0
            and total_finished > 0
            and int(summary.get("pending", 0)) == 0
            and int(summary.get("retry_pending", 0)) == 0
            and int(summary.get("running", 0)) == 0
        ):
            return {"reason": "all_done", "summary": summary, "disk": disk}

        if (time.time() - t0) >= max_wait_sec:
            return {"reason": "periodic_check", "summary": summary, "disk": disk, "slots": slots}

        time.sleep(interval_sec)


def main() -> None:
    ap = argparse.ArgumentParser(description="Wait for next video capture event.")
    ap.add_argument("--config", default=None)
    ap.add_argument("--url", default=None)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--max-wait", type=float, default=1800.0)
    ap.add_argument("--stall", type=float, default=120.0)
    ap.add_argument("--freeze", type=float, default=60.0)
    ap.add_argument("--lost", type=float, default=90.0)
    ap.add_argument("--finalize", type=float, default=360.0)
    ap.add_argument("--min-free-gb", type=float, default=None)
    args = ap.parse_args()

    cfg = config_loader.load_config(config_path=args.config, cli_overrides={"min_free_gb": args.min_free_gb})
    url = args.url or f"http://{cfg['host']}:{cfg['port']}/status"
    out = wait_for_event(
        status_url=url,
        interval_sec=args.interval,
        max_wait_sec=args.max_wait,
        stall_sec=args.stall,
        freeze_sec=args.freeze,
        lost_sec=args.lost,
        finalize_sec=args.finalize,
        min_free_gb=float(cfg["min_free_gb"]),
    )
    print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
