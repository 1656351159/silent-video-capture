import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
XG_JS = SCRIPTS_DIR / "xgplayer_init.js"
REC_JS = SCRIPTS_DIR / "video_recorder_inject.js"


def _run_node(script: str) -> dict:
    r = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert r.returncode == 0, f"node failed (rc={r.returncode}):\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_js_syntax_valid_in_node():
    for js_file in (XG_JS, REC_JS):
        assert js_file.exists(), f"missing {js_file}"
        r = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


def test_injector_aborts_before_play_when_setsinkid_fails():
    rec_path = str(REC_JS).replace("\\", "\\\\")
    script = f"""
const {{ startVideoCapture }} = require("{rec_path}");
let playCalls = 0;
const fetchCalls = [];
const fakeVideo = {{
  videoWidth: 1920, videoHeight: 1080, duration: 100, currentTime: 0, playbackRate: 1, paused: true, ended: false, readyState: 4,
  play: async () => {{ playCalls++; fakeVideo.paused = false; }},
  pause: () => {{ fakeVideo.paused = true; }},
  captureStream: () => ({{ getVideoTracks: () => [{{ kind: 'video', stop: () => {{}} }}] }}),
  getVideoPlaybackQuality: () => ({{ totalVideoFrames: 10, droppedVideoFrames: 0 }}),
  addEventListener: () => {{}},
}};
global.window = {{ location: {{ href: "https://lms.example.com/courses/a/lesson/01" }} }};
global.document = {{
  body: {{ innerText: "Course Replay" }},
  head: {{ appendChild: () => {{}} }},
  getElementById: () => null,
  createElement: () => ({{ id: '', textContent: '' }}),
  querySelector: (s) => s === 'video' ? fakeVideo : null,
  querySelectorAll: () => [],
}};
Object.defineProperty(globalThis, 'navigator', {{ configurable: true, value: {{ mediaDevices: {{ enumerateDevices: async () => [] }} }} }});
global.AudioContext = class {{
  async setSinkId() {{ throw new Error("NotFoundError: virtual sink missing"); }}
  createMediaElementSource() {{ return {{ connect: () => {{}} }}; }}
  createGain() {{ return {{ gain: {{ value: 1 }}, connect: () => {{}} }}; }}
  createMediaStreamDestination() {{ return {{ stream: {{ getAudioTracks: () => [{{ kind: 'audio' }}] }} }}; }}
  get destination() {{ return {{}}; }}
}};
global.MediaStream = class {{ constructor(tracks) {{ this.tracks = tracks; }} }};
global.MediaRecorder = class {{ static isTypeSupported() {{ return true; }} }};
global.fetch = async (url, opts) => {{ fetchCalls.push({{url, body: opts && opts.body}}); return {{ ok: true, json: async () => ({{ok:true}}) }}; }};

(async () => {{
  const res = await startVideoCapture({{
    slot: 1, lessonKey: "course_a_L01", serverUrl: "http://127.0.0.1:18765",
    stagingPath: "/tmp/a.webm", videoBps: 1200000, audioBps: 128000,
    sinkId: "virtual-sink-01"
  }});
  console.log(JSON.stringify({{ res, playCalls, fetchCalls }}));
}})();
"""
    out = _run_node(script)
    assert out["res"]["started"] is False
    assert out["playCalls"] == 0, "MUST NOT call video.play() when setSinkId fails!"
    assert "sink" in (out["res"].get("error") or "").lower() or "notfound" in (out["res"].get("error") or "").lower()


def test_injector_chunk_modes_and_type3_stop_guard():
    rec_path = str(REC_JS).replace("\\", "\\\\")
    script = f"""
const {{ startVideoCapture }} = require("{rec_path}");
const listeners = {{}};
let pausedCalls = 0;
let recorderStopCalls = 0;
const fetchLog = [];
const fakeVideo = {{
  videoWidth: 1280, videoHeight: 720, duration: 100, currentTime: 0, playbackRate: 1, paused: true, ended: false, readyState: 4,
  play: async () => {{ fakeVideo.paused = false; }},
  pause: () => {{ pausedCalls++; fakeVideo.paused = true; }},
  captureStream: () => ({{ getVideoTracks: () => [{{ kind: 'video', stop: () => {{}} }}] }}),
  getVideoPlaybackQuality: () => ({{ totalVideoFrames: 120, droppedVideoFrames: 0 }}),
  addEventListener: (ev, fn) => {{ (listeners[ev] = listeners[ev] || []).push(fn); }},
}};
let lastRec = null;
global.window = {{ location: {{ href: "https://lms.example.com/p/course/video/v_01" }}, __mesList: [] }};
global.document = {{
  body: {{ innerText: "Course Lesson" }},
  head: {{ appendChild: () => {{}} }},
  getElementById: () => null,
  createElement: () => ({{ id: '', textContent: '' }}),
  querySelector: (s) => s === 'video' ? fakeVideo : null,
  querySelectorAll: () => [],
}};
Object.defineProperty(globalThis, 'navigator', {{ configurable: true, value: {{ mediaDevices: {{ enumerateDevices: async () => [{{ kind: 'audiooutput', label: 'VB-Audio Virtual Cable', deviceId: 'virt-real-id' }}] }} }} }});
global.AudioContext = class {{
  constructor() {{ this.state = 'running'; this.sinkId = ''; }}
  async resume() {{}}
  async setSinkId(id) {{ this.sinkId = id; }}
  createMediaElementSource() {{ return {{ connect: () => {{}} }}; }}
  createGain() {{ return {{ gain: {{ value: 1 }}, connect: () => {{}} }}; }}
  createMediaStreamDestination() {{ return {{ stream: {{ getAudioTracks: () => [{{ kind: 'audio' }}] }} }}; }}
  get destination() {{ return {{}}; }}
}};
global.MediaStream = class {{ constructor(tracks) {{ this.tracks = tracks; }} }};
global.MediaRecorder = class {{
  static isTypeSupported(m) {{ return m === 'video/webm;codecs=h264,opus'; }}
  constructor(stream, opts) {{ this.state = 'inactive'; this.opts = opts; lastRec = this; }}
  start(ts) {{ this.state = 'recording'; this.timeslice = ts; }}
  stop() {{
    recorderStopCalls++;
    this.state = 'inactive';
    if (this.onstop) this.onstop();
  }}
}};
global.fetch = async (url, opts) => {{
  fetchLog.push({{ url, method: opts && opts.method }});
  return {{ ok: true, json: async () => ({{ ok: true }}) }};
}};

(async () => {{
  const res = await startVideoCapture({{
    slot: 2, lessonKey: "course_b_L02", serverUrl: "http://127.0.0.1:18765",
    stagingPath: "/tmp/b2.webm", videoBps: 900000, audioBps: 128000,
    isType3: true, heartbeatMs: 999999, resumeGuardMs: 0, retryDelaysMs: [1, 1, 1, 1]
  }});
  fakeVideo.playbackRate = 1.5;
  (listeners['ratechange'] || []).forEach(fn => fn());
  const lockedRate = fakeVideo.playbackRate;

  lastRec.ondataavailable({{ data: {{ size: 4, arrayBuffer: async () => new Uint8Array([1,2,3,4]).buffer }} }});
  lastRec.ondataavailable({{ data: {{ size: 4, arrayBuffer: async () => new Uint8Array([5,6,7,8]).buffer }} }});
  lastRec.ondataavailable({{ data: {{ size: 4, arrayBuffer: async () => new Uint8Array([9,10,11,12]).buffer }} }});

  fakeVideo.currentTime = 99.5;
  (listeners['timeupdate'] || []).forEach(fn => fn());

  await new Promise(r => setTimeout(r, 80));
  console.log(JSON.stringify({{ res, lockedRate, pausedCalls, recorderStopCalls, fetchLog }}));
}})();
"""
    out = _run_node(script)
    assert out["res"]["started"] is True
    assert out["res"]["sinkId"] == "virt-real-id"
    assert out["lockedRate"] == 1.0
    assert out["pausedCalls"] >= 1
    assert out["recorderStopCalls"] == 1

    urls = [x["url"] for x in out["fetchLog"]]
    upload_urls = [u for u in urls if "mode=" in u]
    assert len(upload_urls) == 3
    assert "mode=wb" in upload_urls[0]
    assert "mode=ab" in upload_urls[1]
    assert "mode=ab" in upload_urls[2]
    done_idx = [i for i, u in enumerate(urls) if u.endswith("/done")]
    last_up_idx = max(i for i, u in enumerate(urls) if "mode=" in u)
    assert len(done_idx) == 1 and done_idx[0] > last_up_idx


def test_injector_reports_video_duration_in_done_and_supports_stop_before_end_sec():
    rec_path = str(REC_JS).replace("\\", "\\\\")
    script = f"""
const {{ startVideoCapture }} = require("{rec_path}");
const listeners = {{}};
let donePayload = null;
const fakeVideo = {{
  videoWidth: 1280, videoHeight: 720, duration: 245.5, currentTime: 0, playbackRate: 1, paused: true, ended: false, readyState: 4,
  play: async () => {{ fakeVideo.paused = false; }},
  pause: () => {{ fakeVideo.paused = true; }},
  captureStream: () => ({{ getVideoTracks: () => [{{ kind: 'video', stop: () => {{}} }}] }}),
  getVideoPlaybackQuality: () => ({{ totalVideoFrames: 80, droppedVideoFrames: 0 }}),
  addEventListener: (ev, fn) => {{ (listeners[ev] = listeners[ev] || []).push(fn); }},
}};
let lastRec = null;
global.window = {{ location: {{ href: "https://lms.example.com/lesson/03" }}, __mesList: [] }};
global.document = {{
  body: {{ innerText: "Lesson 3" }}, head: {{ appendChild: () => {{}} }},
  getElementById: () => null, createElement: () => ({{ id: '', textContent: '' }}),
  querySelector: (s) => s === 'video' ? fakeVideo : null, querySelectorAll: () => [],
}};
Object.defineProperty(globalThis, 'navigator', {{ configurable: true, value: {{ mediaDevices: {{ enumerateDevices: async () => [] }} }} }});
global.AudioContext = class {{
  constructor() {{ this.state = 'running'; }}
  async setSinkId(id) {{ this.sinkId = id; }}
  createMediaElementSource() {{ return {{ connect: () => {{}} }}; }}
  createGain() {{ return {{ gain: {{ value: 1 }}, connect: () => {{}} }}; }}
  createMediaStreamDestination() {{ return {{ stream: {{ getAudioTracks: () => [{{ kind: 'audio' }}] }} }}; }}
  get destination() {{ return {{}}; }}
}};
global.MediaStream = class {{ constructor(t) {{ this.t = t; }} }};
global.MediaRecorder = class {{
  static isTypeSupported() {{ return true; }}
  constructor() {{ this.state = 'inactive'; lastRec = this; }}
  start() {{ this.state = 'recording'; }}
  stop() {{ this.state = 'inactive'; if (this.onstop) this.onstop(); }}
}};
global.fetch = async (url, opts) => {{
  if (url.endsWith('/done')) donePayload = JSON.parse(opts.body);
  return {{ ok: true, json: async () => ({{ ok: true }}) }};
}};

(async () => {{
  await startVideoCapture({{
    slot: 1, lessonKey: "course_c_L01", serverUrl: "http://127.0.0.1:18765",
    stagingPath: "/tmp/c1.webm", sinkId: "explicit-virt-01",
    stopBeforeEndSec: 1.5, heartbeatMs: 999999, resumeGuardMs: 0, retryDelaysMs: [1]
  }});
  fakeVideo.currentTime = 244.2;
  (listeners['timeupdate'] || []).forEach(fn => fn());
  await new Promise(r => setTimeout(r, 40));
  console.log(JSON.stringify({{ donePayload }}));
}})();
"""
    out = _run_node(script)
    assert out["donePayload"] is not None
    assert out["donePayload"]["videoDuration"] == 245.5


def test_xgplayer_init_wraps_audiocontext_and_tracks_meslist_with_explicit_config():
    xg_path = str(XG_JS).replace("\\", "\\\\")
    script = f"""
const fs = require("fs");
const events = [];
class BaseAudioContext {{
  suspend() {{ events.push('suspend'); return Promise.resolve(); }}
  setSinkId(id) {{ events.push('setSinkId:' + id); return Promise.resolve(); }}
  resume() {{ events.push('resume'); return Promise.resolve(); }}
  createMediaElementSource(el) {{ return {{ el, kind: 'mes' }}; }}
}}
global.window = {{
  __SILENT_CAPTURE_CONFIG: {{ sinkId: "origin-virt-sink-42" }},
  AudioContext: BaseAudioContext,
  webkitAudioContext: BaseAudioContext
}};
eval(fs.readFileSync("{xg_path}", "utf8"));
const ctx = new global.window.AudioContext();
const fakeEl = {{ tagName: 'VIDEO' }};
const node = ctx.createMediaElementSource(fakeEl);
setTimeout(() => {{
  console.log(JSON.stringify({{
    events,
    sinkBound: ctx.__sinkBound,
    sinkError: ctx.__sinkError,
    mesCount: global.window.__mesList.length,
    sameEl: global.window.__mesList[0].el === fakeEl,
    sameNode: global.window.__mesList[0].node === node
  }}));
}}, 30);
"""
    out = _run_node(script)
    assert out["events"] == ["suspend", "setSinkId:origin-virt-sink-42", "resume"]
    assert out["sinkBound"] == "origin-virt-sink-42"
    assert out["sinkError"] is None
    assert out["mesCount"] == 1
    assert out["sameEl"] is True
    assert out["sameNode"] is True


def test_xgplayer_init_fail_closed_suspends_and_mutes_when_enumerate_labels_empty():
    xg_path = str(XG_JS).replace("\\", "\\\\")
    script = f"""
const fs = require("fs");
const events = [];
const fakeMedia = {{ muted: false, paused: false, pause() {{ this.paused = true; }} }};
class BaseAudioContext {{
  suspend() {{ events.push('suspend'); return Promise.resolve(); }}
  setSinkId(id) {{ events.push('setSinkId:' + id); return Promise.resolve(); }}
  resume() {{ events.push('resume'); return Promise.resolve(); }}
  createMediaElementSource(el) {{ return {{ el }}; }}
}}
global.window = {{ AudioContext: BaseAudioContext, webkitAudioContext: BaseAudioContext }};
global.document = {{ querySelectorAll: () => [fakeMedia] }};
Object.defineProperty(globalThis, 'navigator', {{
  configurable: true,
  value: {{
    mediaDevices: {{
      enumerateDevices: async () => [{{ kind: 'audiooutput', label: '', deviceId: '' }}]
    }}
  }}
}});
eval(fs.readFileSync("{xg_path}", "utf8"));
const ctx = new global.window.AudioContext();
setTimeout(() => {{
  console.log(JSON.stringify({{
    events,
    sinkError: ctx.__sinkError,
    muted: fakeMedia.muted,
    paused: fakeMedia.paused
  }}));
}}, 30);
"""
    out = _run_node(script)
    assert "suspend" in out["events"]
    assert "resume" not in out["events"]
    assert not any(e.startswith("setSinkId:") for e in out["events"])
    assert out["sinkError"]
    assert out["muted"] is True
    assert out["paused"] is True


def test_xgplayer_init_resolves_dynamic_sink_pattern_then_resumes():
    xg_path = str(XG_JS).replace("\\", "\\\\")
    script = f"""
const fs = require("fs");
const events = [];
class BaseAudioContext {{
  suspend() {{ events.push('suspend'); return Promise.resolve(); }}
  setSinkId(id) {{ events.push('setSinkId:' + id); return Promise.resolve(); }}
  resume() {{ events.push('resume'); return Promise.resolve(); }}
  createMediaElementSource(el) {{ return {{ el }}; }}
}}
global.window = {{
  __SILENT_CAPTURE_CONFIG: {{ sinkPattern: "blackhole|cable" }},
  AudioContext: BaseAudioContext,
  webkitAudioContext: BaseAudioContext
}};
Object.defineProperty(globalThis, 'navigator', {{
  configurable: true,
  value: {{
    mediaDevices: {{
      enumerateDevices: async () => [
        {{ kind: 'audiooutput', label: 'Speakers (Realtek)', deviceId: 'default' }},
        {{ kind: 'audiooutput', label: 'BlackHole 2ch', deviceId: 'bh-2ch-id' }}
      ]
    }}
  }}
}});
eval(fs.readFileSync("{xg_path}", "utf8"));
const ctx = new global.window.AudioContext();
setTimeout(() => {{
  console.log(JSON.stringify({{ events, sinkBound: ctx.__sinkBound, sinkError: ctx.__sinkError }}));
}}, 30);
"""
    out = _run_node(script)
    assert out["events"] == ["suspend", "setSinkId:bh-2ch-id", "resume"]
    assert out["sinkBound"] == "bh-2ch-id"
    assert out["sinkError"] is None


def test_injector_rejects_empty_or_default_sinkid_without_hardcoded_fallback():
    rec_path = str(REC_JS).replace("\\", "\\\\")
    script = f"""
const {{ startVideoCapture }} = require("{rec_path}");
let playCalls = 0;
let setSinkCalls = [];
const fakeVideo = {{
  videoWidth: 1920, videoHeight: 1080, duration: 100, currentTime: 0, playbackRate: 1, paused: true, muted: true, volume: 0,
  play: async () => {{ playCalls++; }},
  pause: () => {{}},
  captureStream: () => ({{ getVideoTracks: () => [{{ kind: 'video' }}] }}),
  getVideoPlaybackQuality: () => ({{ totalVideoFrames: 10, droppedVideoFrames: 0 }}),
  addEventListener: () => {{}},
}};
global.window = {{ location: {{ href: "https://lms.example.com/courses/a/01" }} }};
global.document = {{
  body: {{ innerText: "Replay" }}, head: {{ appendChild: () => {{}} }},
  getElementById: () => null, createElement: () => ({{ id: '', textContent: '' }}),
  querySelector: (s) => s === 'video' ? fakeVideo : null, querySelectorAll: () => [],
}};
Object.defineProperty(globalThis, 'navigator', {{ configurable: true, value: {{ mediaDevices: {{ enumerateDevices: async () => [] }} }} }});
global.AudioContext = class {{
  async setSinkId(id) {{ setSinkCalls.push(id); }}
  createMediaElementSource() {{ return {{ connect: () => {{}} }}; }}
  createGain() {{ return {{ gain: {{ value: 1 }}, connect: () => {{}} }}; }}
  createMediaStreamDestination() {{ return {{ stream: {{ getAudioTracks: () => [{{ kind: 'audio' }}] }} }}; }}
  get destination() {{ return {{}}; }}
}};
global.MediaStream = class {{ constructor(t) {{ this.t = t; }} }};
global.MediaRecorder = class {{ static isTypeSupported() {{ return true; }} }};
global.fetch = async () => ({{ ok: true, json: async () => ({{ok:true}}) }});

(async () => {{
  const rNone = await startVideoCapture({{ slot: 1, lessonKey: "k0", serverUrl: "http://127.0.0.1:18765", stagingPath: "/tmp/a.webm" }});
  const rEmpty = await startVideoCapture({{ slot: 1, lessonKey: "k1", serverUrl: "http://127.0.0.1:18765", stagingPath: "/tmp/a.webm", sinkId: "" }});
  const rDefault = await startVideoCapture({{ slot: 1, lessonKey: "k2", serverUrl: "http://127.0.0.1:18765", stagingPath: "/tmp/a.webm", sinkId: "default" }});
  console.log(JSON.stringify({{ rNone, rEmpty, rDefault, playCalls, setSinkCalls }}));
}})();
"""
    out = _run_node(script)
    assert out["rNone"]["started"] is False
    assert out["rEmpty"]["started"] is False
    assert out["rDefault"]["started"] is False
    assert out["playCalls"] == 0
    assert out["setSinkCalls"] == []


def test_injector_auto_resume_seek_protection_and_upload_failure_stops_and_unmutes():
    rec_path = str(REC_JS).replace("\\", "\\\\")
    script = f"""
const {{ startVideoCapture }} = require("{rec_path}");
const listeners = {{}};
let recStops = 0;
let uploadCount = 0;
let donePayload = null;
const fakeVideo = {{
  videoWidth: 1280, videoHeight: 720, duration: 100, currentTime: 0, playbackRate: 1, paused: true, muted: true, volume: 0.2,
  play: async () => {{ fakeVideo.paused = false; }},
  pause: () => {{ fakeVideo.paused = true; }},
  captureStream: () => ({{ getVideoTracks: () => [{{ kind: 'video' }}] }}),
  getVideoPlaybackQuality: () => ({{ totalVideoFrames: 50, droppedVideoFrames: 0 }}),
  addEventListener: (ev, fn) => {{ (listeners[ev] = listeners[ev] || []).push(fn); }},
}};
let lastRec = null;
global.window = {{ location: {{ href: "https://lms.example.com/p/course/video/v_1" }}, __mesList: [] }};
global.document = {{
  body: {{ innerText: "Lesson" }}, head: {{ appendChild: () => {{}} }},
  getElementById: () => null, createElement: () => ({{ id: '', textContent: '' }}),
  querySelector: (s) => s === 'video' ? fakeVideo : null, querySelectorAll: () => [],
}};
Object.defineProperty(globalThis, 'navigator', {{ configurable: true, value: {{ mediaDevices: {{ enumerateDevices: async () => [{{ kind: 'audiooutput', label: 'Virtual Audio Device', deviceId: 'virt-1' }}] }} }} }});
global.AudioContext = class {{
  constructor() {{ this.state = 'running'; }}
  async setSinkId(id) {{ this.sinkId = id; }}
  createMediaElementSource() {{ return {{ connect: () => {{}} }}; }}
  createGain() {{ return {{ gain: {{ value: 1 }}, connect: () => {{}} }}; }}
  createMediaStreamDestination() {{ return {{ stream: {{ getAudioTracks: () => [{{ kind: 'audio' }}] }} }}; }}
  get destination() {{ return {{}}; }}
}};
global.MediaStream = class {{ constructor(t) {{ this.t = t; }} }};
global.MediaRecorder = class {{
  static isTypeSupported(m) {{ return m === 'video/webm;codecs=h264,opus'; }}
  constructor() {{ this.state = 'inactive'; lastRec = this; }}
  start() {{ this.state = 'recording'; }}
  stop() {{ recStops++; this.state = 'inactive'; if (this.onstop) this.onstop(); }}
}};
global.fetch = async (url, opts) => {{
  if (url.includes('mode=')) {{
    uploadCount++;
    return {{ ok: false, status: 500 }};
  }}
  if (url.endsWith('/done')) {{
    donePayload = JSON.parse(opts.body);
  }}
  return {{ ok: true, json: async () => ({{ ok: true }}) }};
}};

(async () => {{
  const res = await startVideoCapture({{
    slot: 1, lessonKey: "course_b_L02", serverUrl: "http://127.0.0.1:18765",
    stagingPath: "/tmp/a.webm", sinkId: "virt-1", isType3: true, heartbeatMs: 999999, retryDelaysMs: [1, 1, 1, 1]
  }});
  const unmutedAfterStart = (fakeVideo.muted === false && fakeVideo.volume === 1.0);
  fakeVideo.currentTime = 99.5;
  (listeners['timeupdate'] || []).forEach(fn => fn());
  const reseekedToZero = fakeVideo.currentTime === 0 && recStops === 0;

  lastRec.ondataavailable({{ data: {{ size: 4, arrayBuffer: async () => new Uint8Array([1,2,3,4]).buffer }} }});
  lastRec.ondataavailable({{ data: {{ size: 4, arrayBuffer: async () => new Uint8Array([5,6,7,8]).buffer }} }});
  await new Promise(r => setTimeout(r, 80));
  console.log(JSON.stringify({{ res, unmutedAfterStart, reseekedToZero, recStops, uploadCount, donePayload }}));
}})();
"""
    out = _run_node(script)
    assert out["res"]["started"] is True
    assert out["unmutedAfterStart"] is True
    assert out["reseekedToZero"] is True
    assert out["recStops"] == 1
    assert out["uploadCount"] == 5
    assert out["donePayload"] is not None and out["donePayload"].get("error")


def test_xgplayer_init_records_sink_error_when_rejected():
    xg_path = str(XG_JS).replace("\\", "\\\\")
    script = f"""
const fs = require("fs");
class FailAudioContext {{
  suspend() {{ return Promise.resolve(); }}
  setSinkId() {{ return Promise.reject(new Error("virtual sink unplugged")); }}
  resume() {{ return Promise.resolve(); }}
  createMediaElementSource(el) {{ return {{ el }}; }}
}}
global.window = {{
  __SILENT_CAPTURE_CONFIG: {{ sinkId: "virt-unplugged" }},
  AudioContext: FailAudioContext,
  webkitAudioContext: FailAudioContext
}};
eval(fs.readFileSync("{xg_path}", "utf8"));
const ctx = new global.window.AudioContext();
setTimeout(() => {{
  console.log(JSON.stringify({{ sinkError: ctx.__sinkError }}));
}}, 25);
"""
    out = _run_node(script)
    assert out["sinkError"] and "unplugged" in out["sinkError"].lower()


def test_combined_xgplayer_init_and_recorder_reuses_mes_and_recovers_explicit_sink_and_blocks_reset():
    xg_path = str(XG_JS).replace("\\", "\\\\")
    rec_path = str(REC_JS).replace("\\", "\\\\")
    script = f"""
const fs = require("fs");
const {{ startVideoCapture }} = require("{rec_path}");
let mesCalls = 0;
let playCalls = 0;
let setSinkCalls = [];
const fakeVideo = {{
  videoWidth: 1280, videoHeight: 720, duration: 100, currentTime: 0, playbackRate: 1, paused: true, muted: true, volume: 1,
  play: async () => {{ playCalls++; fakeVideo.paused = false; }},
  pause: () => {{ fakeVideo.paused = true; }},
  captureStream: () => ({{ getVideoTracks: () => [{{ kind: 'video', stop: () => {{}} }}] }}),
  getVideoPlaybackQuality: () => ({{ totalVideoFrames: 50, droppedVideoFrames: 0 }}),
  addEventListener: () => {{}},
}};
class BaseAC {{
  constructor() {{ this.state = 'running'; this.sinkId = ''; }}
  async suspend() {{ this.state = 'suspended'; }}
  async resume() {{ this.state = 'running'; }}
  async setSinkId(id) {{ setSinkCalls.push(id); this.sinkId = id; }}
  createMediaElementSource(el) {{
    mesCalls++;
    if (mesCalls > 1) throw new Error("InvalidStateError: HTMLMediaElement already connected");
    return {{ el, connect: () => {{}} }};
  }}
  createGain() {{ return {{ gain: {{ value: 1 }}, connect: () => {{}} }}; }}
  createMediaStreamDestination() {{ return {{ stream: {{ getAudioTracks: () => [{{ kind: 'audio' }}] }} }}; }}
  get destination() {{ return {{}}; }}
}}
global.window = {{ location: {{ href: "https://lms.example.com/lesson/1" }}, AudioContext: BaseAC, webkitAudioContext: BaseAC }};
global.document = {{
  body: {{ innerText: "Lesson" }}, head: {{ appendChild: () => {{}} }},
  getElementById: () => null, createElement: () => ({{ id: '', textContent: '' }}),
  querySelector: (s) => s === 'video' ? fakeVideo : null, querySelectorAll: () => [fakeVideo],
}};
Object.defineProperty(globalThis, 'navigator', {{
  configurable: true,
  value: {{ mediaDevices: {{ enumerateDevices: async () => [{{ kind: 'audiooutput', label: '', deviceId: '' }}] }} }}
}});
global.MediaStream = class {{ constructor(t) {{ this.t = t; }} }};
global.MediaRecorder = class {{
  static isTypeSupported() {{ return true; }}
  constructor() {{ this.state = 'inactive'; }}
  start() {{ this.state = 'recording'; }}
  stop() {{ this.state = 'inactive'; }}
}};
global.fetch = async () => ({{ ok: true, json: async () => ({{ ok: true }}) }});

eval(fs.readFileSync("{xg_path}", "utf8"));
global.AudioContext = global.window.AudioContext;

(async () => {{
  // Player creates AudioContext & MediaElementSource while enumerateDevices() has empty labels (initial fail-closed)
  const playerCtx = new global.window.AudioContext();
  playerCtx.createMediaElementSource(fakeVideo);
  await new Promise(r => setTimeout(r, 20));
  const initialErr = playerCtx.__sinkError;

  // Attempt by page code to reset sink back to default must be rejected
  let resetRejected = false;
  try {{ await playerCtx.setSinkId("default"); }} catch (_) {{ resetRejected = true; }}

  // startVideoCapture called with explicit sinkId WITHOUT isType3/reuseExistingAudioNode must reuse existing mes AND recover
  const res = await startVideoCapture({{
    slot: 1, lessonKey: "course_b_L01", serverUrl: "http://127.0.0.1:18765",
    stagingPath: "/tmp/b1.webm", sinkId: "explicit-virt-99", heartbeatMs: 999999, retryDelaysMs: [1]
  }});
  const snap = {{ initialErr, resetRejected, res, mesCalls, playCalls, setSinkCalls, sinkBound: playerCtx.__sinkBound, ctxState: playerCtx.state }};
  if (global.window.__activeCapture) global.window.__activeCapture.stopCapture();
  console.log(JSON.stringify(snap));
}})();
"""
    out = _run_node(script)
    assert out["initialErr"]
    assert out["resetRejected"] is True
    assert out["res"]["started"] is True, out
    assert out["mesCalls"] == 1
    assert out["playCalls"] == 1
    assert out["sinkBound"] == "explicit-virt-99"
    assert out["ctxState"] == "running"


def test_injector_play_failure_does_not_emit_spurious_done():
    rec_path = str(REC_JS).replace("\\", "\\\\")
    script = f"""
const {{ startVideoCapture }} = require("{rec_path}");
const fetchUrls = [];
const fakeVideo = {{
  videoWidth: 1280, videoHeight: 720, duration: 100, currentTime: 0, playbackRate: 1, paused: true, muted: true, volume: 1,
  play: async () => {{ throw new Error("NotAllowedError: autoplay blocked"); }},
  pause: () => {{}},
  captureStream: () => ({{ getVideoTracks: () => [{{ kind: 'video', stop: () => {{}} }}] }}),
  getVideoPlaybackQuality: () => ({{ totalVideoFrames: 0, droppedVideoFrames: 0 }}),
  addEventListener: () => {{}},
}};
global.window = {{ location: {{ href: "https://lms.example.com/lesson/1" }} }};
global.document = {{
  body: {{ innerText: "Lesson" }}, head: {{ appendChild: () => {{}} }},
  getElementById: () => null, createElement: () => ({{ id: '', textContent: '' }}),
  querySelector: (s) => s === 'video' ? fakeVideo : null, querySelectorAll: () => [],
}};
Object.defineProperty(globalThis, 'navigator', {{ configurable: true, value: {{ mediaDevices: {{ enumerateDevices: async () => [] }} }} }});
global.AudioContext = class {{
  constructor() {{ this.state = 'running'; }}
  async setSinkId(id) {{ this.sinkId = id; }}
  createMediaElementSource() {{ return {{ connect: () => {{}} }}; }}
  createGain() {{ return {{ gain: {{ value: 1 }}, connect: () => {{}} }}; }}
  createMediaStreamDestination() {{ return {{ stream: {{ getAudioTracks: () => [{{ kind: 'audio' }}] }} }}; }}
  get destination() {{ return {{}}; }}
}};
global.MediaStream = class {{ constructor(t) {{ this.t = t; }} }};
global.MediaRecorder = class {{
  static isTypeSupported() {{ return true; }}
  constructor() {{ this.state = 'inactive'; }}
  start() {{ this.state = 'recording'; }}
  stop() {{ this.state = 'inactive'; if (this.onstop) this.onstop(); }}
}};
global.fetch = async (url) => {{ fetchUrls.push(url); return {{ ok: true, json: async () => ({{ ok: true }}) }}; }};

(async () => {{
  const res = await startVideoCapture({{
    slot: 1, lessonKey: "course_a_L01", serverUrl: "http://127.0.0.1:18765",
    stagingPath: "/tmp/a1.webm", sinkId: "virt-01", heartbeatMs: 999999, retryDelaysMs: [1]
  }});
  await new Promise(r => setTimeout(r, 30));
  console.log(JSON.stringify({{ res, fetchUrls }}));
}})();
"""
    out = _run_node(script)
    assert out["res"]["started"] is False
    assert "play_failed" in out["res"]["error"]
    assert not any(u.endswith("/done") for u in out["fetchUrls"]), f"Spurious /done emitted: {out['fetchUrls']}"
