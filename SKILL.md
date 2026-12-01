---
name: silent-video-capture
description: Use when archiving authorized web course or replay videos silently in parallel Chrome windows on Windows, or when configuring per-origin virtual audio sinks and lossless MP4 QC pipelines.
---

# Silent Video Capture

## Overview

Archive authorized web videos unattended in parallel visible Chrome windows at 1.0x speed, routing audio strictly to a non-default OS virtual audio sink and automatically verifying every output MP4 through a 5-point QC gate.

## Non-Negotiable Rules

1. **Authorized 1.0x playback only.** Archive only videos the user is already authorized to watch in their own logged-in Chrome profile. Never bypass DRM, paywalls, authentication, or speed up playback past `1.0x`.
2. **Hard OS virtual-audio-sink gate (fail-closed).** Never run unattended capture by muting tabs/videos, using `"default"`/`"communications"` sinks, or using unverified `{ type: "none" }`. A real non-default OS virtual audio output (e.g., VB-Audio Virtual Cable, BlackHole, UU Virtual Audio) MUST be bound via `AudioContext.setSinkId()` before `video.play()`.
3. **Drive desktop Chrome with `chrome-devtools` MCP only.** Never use a sandboxed browser subagent — it lacks the user's logged-in cookies, Win32 `Chrome_WidgetWin_1` tiling, and `navigate_page(initScript=...)`.
4. **Public/private config isolation.** Store personal paths (`primary_root`, `overflow_root`, `staging_dir`), `cors_origins`, `forbidden_path_segments`, and `origin_sink_ids` exclusively in gitignored `config.local.json` (and personal manifests in gitignored `local/`). Never write personal data into tracked files. Keep `staging_dir` on a fast local scratch drive separate from a tight `primary_root` archive drive.

## When NOT to Use

- Target video is DRM-encrypted, behind an unauthorized paywall, or requires non-Windows window tiling/keep-awake (note: `window_manager.py`, `tile_windows.ps1`, and `keep_awake.py` are Windows-only; `capture_server.py`, `finish_video.py`, `wait_next_event.py`, and JS injectors are OS-agnostic).

## Workflow

Run all commands from this skill's directory using explicit interpreters (`python scripts/...`, `node ...`). Every script auto-loads `config.local.json` when present (precedence: CLI > `CAPTURE_*` env > `config.local.json` > safe defaults).

### 1. Pre-Flight: Per-Origin Virtual Sink & Local Config
- Verify Chrome is connected to `chrome-devtools` MCP and an OS virtual audio output exists (Windows: `Get-CimInstance Win32_SoundDevice | Select-Object Name`), keeping physical speakers as OS Default.
- Create `config.local.json` from `config.example.json` if absent; set `cors_origins` to exact scheme+host origins (no trailing slash), `primary_root`, separate `staging_dir`, and any `forbidden_path_segments`.
- **Chromium permission & per-origin salt gate:** On any fresh HTTPS origin where `enumerateDevices()` returns empty `label`/`deviceId`, run this one-time discovery snippet via `chrome-devtools` `evaluate_script` (click **Allow** once; mic track stops immediately), then store the returned non-default `deviceId` under `origin_sink_ids[<origin>]` in `config.local.json`:
  ```js
  (async () => {
    const s = await navigator.mediaDevices.getUserMedia({ audio: true });
    s.getTracks().forEach(t => t.stop());
    return (await navigator.mediaDevices.enumerateDevices())
      .filter(d => d.kind === "audiooutput")
      .map(d => ({ label: d.label, deviceId: d.deviceId }));
  })();
  ```

### 2. Queue, Server, and Keep-Awake
1. Put lesson entries in gitignored `local/lessons.json` (schema in `examples/lessons.example.json`; `duration_sec` is optional — dated items sort LPT longest-first, undated items append after and auto-use `video.duration` on `/done`).
2. Initialize crash-resumable queue:
   ```powershell
   python scripts/init_queue.py --input local/lessons.json --max-slots 6
   ```
3. Start background processes:
   ```powershell
   python scripts/capture_server.py
   python scripts/keep_awake.py stop.flag 43200
   ```

### 3. Spawn, Tile, and 2-Minute Spike Gate
1. Spawn `N` top-level Chrome windows (`window_manager.spawn_chrome_window("about:blank")`), discover pages via `chrome-devtools` `list_pages`, tag each page's `document.title` with `__CAP_SLOT_1__`..`__CAP_SLOT_N__`, record slot→pageId in `slot_pages.json`, and tile with zero overlap:
   ```powershell
   python -c "import sys; sys.path.insert(0, 'scripts'); import window_manager as wm; print(wm.tile_slots(wm.compute_grid(6, *wm.get_working_area())))"
   ```
2. Before long unattended runs, run a 2-minute spike (`maxDurationSec: 120`, `skipRemux: true`), save results to `local/spike.json`, and obey `evaluate_spike.py` (6→4 slot fallback if `dropped_pct > 5%` or stall; bitrate calibration if projected size exceeds primary usable space):
   ```powershell
   python scripts/evaluate_spike.py --results local/spike.json --primary-free-gb <GB> --staging-free-gb <GB> --progress video_progress.json
   ```

### 4. Inject & Run Zero-Token Rotation Loop
For each slot assignment:
1. Reserve slot & get exact resolved `staging_path` (`<staging_dir>/<lesson_key>.webm`):
   ```powershell
   python scripts/ops.py assign <slot> <lesson_key>
   ```
2. In `chrome-devtools` MCP (`select_page` for that slot):
   - Navigate using **`navigate_page(url=..., initScript=...)`** where `initScript` sets `window.__SILENT_CAPTURE_CONFIG = { sinkId: "<origin-sink-id>" };` followed by the contents of `scripts/xgplayer_init.js` (suspends `AudioContext` fail-closed until virtual sink binds).
   - Once loaded, evaluate `scripts/video_recorder_inject.js`, then call `window.__startVideoCapture({ slot, lessonKey, serverUrl, stagingPath, videoBps, audioBps, sinkId, stopBeforeEndSec, reuseExistingAudioNode })` using the **exact** `staging_path` returned by `ops.py assign`. Confirm `{ started: true, muted: false, sinkId: "<non-default>" }`.
3. Wait without polling tokens:
   ```powershell
   python scripts/wait_next_event.py --max-wait 1800
   ```
4. On event (`remux_done`, `remux_failed`, `stall`, `freeze`, `heartbeat_lost`, `slot_error`, `auth_expired`, `disk_low`, `all_done`): inspect with `python scripts/ops.py status`, acknowledge with `python scripts/ops.py ack <id>`, or release/retry with `python scripts/ops.py release <slot> retry "<reason>"`. Stop assigning on `auth_expired` or `disk_low`.

### 5. Mandatory Teardown
Create `stop.flag` so `keep_awake.py` restores normal OS sleep policy (`ES_CONTINUOUS`) and exits, stop `capture_server.py`, close capture windows, and verify `git status --short` is clean before any push.

## Quick Reference

| Task | Command (run `--help` for all flags) |
|---|---|
| Init / resume LPT queue | `python scripts/init_queue.py --input local/lessons.json --max-slots 6` |
| Start local HTTP + QC server | `python scripts/capture_server.py` |
| Keep display & OS awake (Win) | `python scripts/keep_awake.py stop.flag 43200` |
| Evaluate 2-min spike | `python scripts/evaluate_spike.py --results local/spike.json --primary-free-gb 30 --staging-free-gb 40 --progress video_progress.json` |
| Wait for next event | `python scripts/wait_next_event.py --max-wait 1800` |
| Slot status / ack / assign / release | `python scripts/ops.py status\|ack\|assign\|release ...` |
| Manual single-file remux + QC | `python scripts/finish_video.py <in.webm> <lesson.json> <w> <h>` |
| Run unit tests | `pytest -q` |

## Common Mistakes & Rationalizations

| Rationalization / Mistake | Reality / Required Action |
|---|---|
| "Just mute the tab, no time for virtual audio" | Muted capture records silence and fails QC #3 (`mean_db > -60 dB`); unmuted without virtual `setSinkId` leaks speaker audio. Install/verify a virtual sink or refuse to start. |
| "Run at 2x speed to finish faster" | `video_recorder_inject.js` locks `1.0x`; 2x breaks timing and fails QC #2 (`<=2%` duration). Scale throughput via 4–6 parallel tiled windows instead. |
| "Use the built-in browser subagent" | Sandboxed browser lacks logged-in profile, Win32 tiling, and `initScript`. Always use `chrome-devtools` MCP on desktop Chrome. |
| "Inject `xgplayer_init.js` after page load" | Player already created its `AudioContext` on default speakers. Must pass via `navigate_page(initScript=...)` before load. |
| "Reuse `sinkId` across two course domains" | Chromium salts `audiooutput` `deviceId` per origin. Run the one-time discovery snippet per origin and store in `config.local.json -> origin_sink_ids`. |
| "Put `staging_dir` on a tight archive `D:` drive" | Staging `.webm` growth collides with archive writes. Keep `staging_dir` on a separate fast drive with ≥5 GB free. |
