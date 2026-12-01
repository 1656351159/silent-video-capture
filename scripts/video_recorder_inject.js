(function (root) {
  const DEFAULT_SINK_PATTERN = "virtual|cable|vb-audio|blackhole|uu";
  const DEFAULT_AUTH_URL_REGEX = "\\/login|passport|oauth";
  const DEFAULT_AUTH_TEXT_REGEX = "微信扫码登录|扫码登录观看|请先登录|sign in to continue";
  const MIME_PREFS = [
    "video/webm;codecs=h264,opus",
    "video/webm;codecs=vp9,opus",
    "video/webm;codecs=vp8,opus",
  ];
  const FORBIDDEN_SINKS = new Set(["", "default", "communications"]);

  async function postJson(url, body) {
    try {
      await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch (_) {}
  }

  async function postJsonWithRetry(url, body, delays = [200, 600, 1500, 3000]) {
    let lastErr = null;
    for (let attempt = 0; attempt <= delays.length; attempt++) {
      try {
        const resp = await fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (resp && resp.ok) return true;
        lastErr = new Error("HTTP " + (resp ? resp.status : "no_response"));
      } catch (err) {
        lastErr = err;
      }
      if (attempt < delays.length) {
        await new Promise((r) => setTimeout(r, delays[attempt]));
      }
    }
    return false;
  }

  async function uploadChunkWithRetry(url, buffer, delays = [200, 600, 1500, 3000]) {
    let lastErr = null;
    for (let attempt = 0; attempt <= delays.length; attempt++) {
      try {
        const resp = await fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/octet-stream" },
          body: buffer,
        });
        if (resp && resp.ok) return;
        lastErr = new Error("HTTP " + (resp ? resp.status : "no_response"));
      } catch (err) {
        lastErr = err;
      }
      if (attempt < delays.length) {
        await new Promise((r) => setTimeout(r, delays[attempt]));
      }
    }
    throw lastErr || new Error("chunk upload failed");
  }

  function detectAuthExpired(cfg) {
    const href = (window.location && window.location.href) || "";
    const text = (document.body && document.body.innerText) || "";
    const urlRe = new RegExp((cfg && cfg.authUrlRegex) || DEFAULT_AUTH_URL_REGEX, "i");
    const textRe = new RegExp((cfg && cfg.authTextRegex) || DEFAULT_AUTH_TEXT_REGEX, "i");
    return urlRe.test(href) || textRe.test(text);
  }

  function injectExpandCss() {
    if (!document.head || document.getElementById("__cap_expand_css")) return;
    const style = document.createElement("style");
    style.id = "__cap_expand_css";
    style.textContent = `
      .chat-box, .live-chat, .comment-area, .right-panel, .sidebar, .header, .top-bar { display: none !important; }
      video {
        position: fixed !important;
        inset: 0 !important;
        width: 100vw !important;
        height: 100vh !important;
        max-width: none !important;
        max-height: none !important;
        z-index: 2147483647 !important;
        object-fit: contain !important;
        background: #000 !important;
      }
    `;
    document.head.appendChild(style);
  }

  function trySelectHighestClarity() {
    try {
      const scope = document.querySelector(
        ".xgplayer, .video-player, [class*='player'], [class*='clarity'], [class*='quality'], [class*='definition']"
      );
      if (!scope || !scope.querySelectorAll) return null;
      const items = Array.from(
        scope.querySelectorAll(
          "[class*='clarity'] li, [class*='quality'] li, [class*='definition'] li, [class*='clarity'] button, [class*='quality'] button"
        )
      );
      for (const label of ["原画", "超清", "1080P", "1080p", "Original", "HD"]) {
        const hit = items.find(
          (el) => el && el.textContent && el.textContent.trim() === label && typeof el.click === "function"
        );
        if (hit) {
          hit.click();
          return label;
        }
      }
    } catch (_) {}
    return null;
  }

  function isValidNonDefaultSinkId(id) {
    if (typeof id !== "string") return false;
    const trimmed = id.trim();
    return trimmed.length > 0 && !FORBIDDEN_SINKS.has(trimmed.toLowerCase());
  }

  async function resolveVirtualSinkId(cfg) {
    if (cfg && cfg.sinkId !== undefined) {
      return isValidNonDefaultSinkId(cfg.sinkId) ? cfg.sinkId.trim() : "";
    }
    const patternStr = (cfg && cfg.sinkPattern) || DEFAULT_SINK_PATTERN;
    const re = new RegExp(patternStr, "i");
    try {
      if (
        typeof navigator !== "undefined" &&
        navigator.mediaDevices &&
        typeof navigator.mediaDevices.enumerateDevices === "function"
      ) {
        const devs = await navigator.mediaDevices.enumerateDevices();
        const match = devs.find(
          (d) =>
            d &&
            d.kind === "audiooutput" &&
            isValidNonDefaultSinkId(d.deviceId) &&
            re.test(d.label || "")
        );
        if (match) return match.deviceId.trim();
      }
    } catch (_) {}
    return "";
  }

  async function startVideoCapture(cfg) {
    const serverUrl = (cfg.serverUrl || "http://127.0.0.1:18765").replace(/\/$/, "");
    const slot = Number(cfg.slot);
    const lessonKey = String(cfg.lessonKey);
    const retryDelays = Array.isArray(cfg.retryDelaysMs) ? cfg.retryDelaysMs : [200, 600, 1500, 3000];
    const stopBeforeEndSec =
      cfg.stopBeforeEndSec !== undefined ? Number(cfg.stopBeforeEndSec) : cfg.isType3 ? 0.8 : 0;
    const reuseAudioNode = cfg.reuseExistingAudioNode !== false;

    if (detectAuthExpired(cfg)) {
      await postJsonWithRetry(
        serverUrl + "/heartbeat",
        { slot, lesson_key: lessonKey, authOk: false, error: "auth_expired" },
        retryDelays
      );
      return { started: false, error: "auth_expired" };
    }

    const video = document.querySelector("video");
    if (!video) {
      await postJsonWithRetry(
        serverUrl + "/heartbeat",
        { slot, lesson_key: lessonKey, authOk: true, error: "video_not_found" },
        retryDelays
      );
      return { started: false, error: "video_not_found" };
    }

    injectExpandCss();
    const chosenClarity = trySelectHighestClarity();
    if (chosenClarity && cfg.claritySettleMs !== 0) {
      await new Promise((r) => setTimeout(r, Number(cfg.claritySettleMs || 500)));
    }

    // Hard silent-audio gate: MUST resolve to an explicit non-default virtual audio sink BEFORE video.play().
    const targetSink = await resolveVirtualSinkId(cfg);
    if (!isValidNonDefaultSinkId(targetSink)) {
      const msg = "invalid_or_default_sinkId: refusing to play without explicit virtual audio sink";
      await postJsonWithRetry(
        serverUrl + "/heartbeat",
        { slot, lesson_key: lessonKey, authOk: true, error: msg },
        retryDelays
      );
      return { started: false, error: msg };
    }

    const AC =
      typeof AudioContext !== "undefined" ? AudioContext : window.AudioContext || window.webkitAudioContext;
    let ctx = null;
    let sourceNode = null;

    if (reuseAudioNode && Array.isArray(window.__mesList)) {
      const existing = window.__mesList.find((m) => m && m.el === video);
      if (existing) {
        ctx = existing.ctx;
        sourceNode = existing.node;
      }
    }

    try {
      if (!ctx) ctx = new AC();
      if (typeof ctx.setSinkId !== "function") {
        throw new Error("setSinkId_unsupported");
      }
      await ctx.setSinkId(targetSink);
      if (ctx.state === "suspended" && typeof ctx.resume === "function") {
        await ctx.resume();
      }
    } catch (err) {
      const msg = "setSinkId failed: " + (err && err.message ? err.message : String(err));
      await postJsonWithRetry(
        serverUrl + "/heartbeat",
        { slot, lesson_key: lessonKey, authOk: true, error: msg },
        retryDelays
      );
      return { started: false, error: msg };
    }

    try {
      if (!sourceNode) {
        sourceNode = ctx.createMediaElementSource(video);
      }
      const keepAliveGain = ctx.createGain();
      keepAliveGain.gain.value = 0.001;
      sourceNode.connect(keepAliveGain);
      keepAliveGain.connect(ctx.destination);
      // Only unmute AFTER virtual sink & audio graph are confirmed active.
      video.muted = false;
      video.volume = 1.0;
    } catch (err) {
      const msg = "audio_graph_failed: " + (err && err.message ? err.message : String(err));
      await postJsonWithRetry(
        serverUrl + "/heartbeat",
        { slot, lesson_key: lessonKey, authOk: true, error: msg },
        retryDelays
      );
      return { started: false, error: msg };
    }

    const audioDest = ctx.createMediaStreamDestination();
    sourceNode.connect(audioDest);
    const audioTracks = audioDest.stream.getAudioTracks();

    let videoTracks = [];
    let canvasTimer = null;
    if (cfg.useCanvasFallback) {
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth || 1280;
      canvas.height = video.videoHeight || 720;
      const c2d = canvas.getContext("2d");
      canvasTimer = setInterval(() => {
        try {
          if (video.videoWidth && video.videoHeight) {
            if (canvas.width !== video.videoWidth || canvas.height !== video.videoHeight) {
              canvas.width = video.videoWidth;
              canvas.height = video.videoHeight;
            }
            c2d.drawImage(video, 0, 0, canvas.width, canvas.height);
          }
        } catch (_) {}
      }, 42);
      videoTracks = canvas.captureStream(24).getVideoTracks();
    } else {
      const vStream = video.captureStream();
      videoTracks = vStream.getVideoTracks();
    }

    if (!videoTracks.length || !audioTracks.length) {
      if (canvasTimer) clearInterval(canvasTimer);
      const msg = "missing_tracks(v=" + videoTracks.length + ",a=" + audioTracks.length + ")";
      await postJsonWithRetry(
        serverUrl + "/heartbeat",
        { slot, lesson_key: lessonKey, authOk: true, error: msg },
        retryDelays
      );
      return { started: false, error: msg };
    }

    const mimeType = MIME_PREFS.find((m) => MediaRecorder.isTypeSupported(m)) || "";
    const combined = new MediaStream([videoTracks[0], audioTracks[0]]);
    const recOpts = {
      videoBitsPerSecond: Number(cfg.videoBps || 1200000),
      audioBitsPerSecond: Number(cfg.audioBps || 128000),
    };
    if (mimeType) recOpts.mimeType = mimeType;

    const recorder = new MediaRecorder(combined, recOpts);
    let chunkIdx = 0;
    let bytesSent = 0;
    let postQ = Promise.resolve();
    let uploadFailed = null;
    let finishing = false;
    let resized = false;
    const initW = video.videoWidth || 0;
    const initH = video.videoHeight || 0;

    const getQuality = () => {
      if (typeof video.getVideoPlaybackQuality === "function") {
        const q = video.getVideoPlaybackQuality();
        return {
          totalVideoFrames: Number(q.totalVideoFrames || 0),
          droppedFrames: Number(q.droppedVideoFrames || 0),
        };
      }
      return { totalVideoFrames: 0, droppedFrames: 0 };
    };

    const hbMs = Number(cfg.heartbeatMs || 15000);
    let hbTimer = null;

    const sendHb = () => {
      if (finishing) return;
      const q = getQuality();
      postJson(serverUrl + "/heartbeat", {
        slot,
        lesson_key: lessonKey,
        cur: Number(video.currentTime || 0),
        dur: Number(video.duration || 0),
        bytesSent,
        totalVideoFrames: q.totalVideoFrames,
        droppedFrames: q.droppedFrames,
        videoWidth: video.videoWidth || initW,
        videoHeight: video.videoHeight || initH,
        authOk: !detectAuthExpired(cfg),
        resized,
        error: uploadFailed,
      });
    };

    const stopCapture = () => {
      if (finishing) return;
      finishing = true;
      if (hbTimer) {
        clearInterval(hbTimer);
        hbTimer = null;
      }
      if (canvasTimer) {
        clearInterval(canvasTimer);
        canvasTimer = null;
      }
      try {
        video.pause();
      } catch (_) {}
      try {
        if (recorder.state !== "inactive") recorder.stop();
      } catch (_) {}
    };

    recorder.ondataavailable = (ev) => {
      if (!ev || !ev.data || ev.data.size <= 0 || uploadFailed) return;
      const myIdx = chunkIdx++;
      const mode = myIdx === 0 ? "wb" : "ab";
      const qs = "path=" + encodeURIComponent(cfg.stagingPath) + "&mode=" + mode;
      const url = serverUrl + "/?" + qs;
      const blob = ev.data;
      postQ = postQ
        .then(async () => {
          if (uploadFailed) return;
          const buf = await blob.arrayBuffer();
          await uploadChunkWithRetry(url, buf, retryDelays);
          bytesSent += buf.byteLength || blob.size;
        })
        .catch((err) => {
          uploadFailed = err && err.message ? err.message : String(err);
          stopCapture();
        });
    };

    recorder.onstop = async () => {
      if (hbTimer) {
        clearInterval(hbTimer);
        hbTimer = null;
      }
      if (canvasTimer) {
        clearInterval(canvasTimer);
        canvasTimer = null;
      }
      await postQ;
      const q = getQuality();
      await postJsonWithRetry(
        serverUrl + "/done",
        {
          slot,
          lesson_key: lessonKey,
          staging_path: cfg.stagingPath,
          videoWidth: initW || video.videoWidth || 0,
          videoHeight: initH || video.videoHeight || 0,
          videoDuration: Number(video.duration || 0),
          totalVideoFrames: q.totalVideoFrames,
          droppedFrames: q.droppedFrames,
          skipRemux: Boolean(cfg.skipRemux),
          resized,
          error: uploadFailed,
        },
        retryDelays
      );
    };

    video.addEventListener("ratechange", () => {
      if (video.playbackRate !== 1.0) {
        video.playbackRate = 1.0;
      }
    });

    video.addEventListener("resize", () => {
      if ((initW && video.videoWidth !== initW) || (initH && video.videoHeight !== initH)) {
        resized = true;
      }
    });

    const maxDur = Number(cfg.maxDurationSec || 0);
    const resumeGuardMs = cfg.resumeGuardMs === undefined ? 5000 : Number(cfg.resumeGuardMs);
    const startedAtMs = Date.now();

    video.addEventListener("timeupdate", () => {
      if (finishing) return;
      const cur = Number(video.currentTime || 0);
      const dur = Number(video.duration || 0);
      const elapsedMs = Date.now() - startedAtMs;
      // Guard against LMS players auto-resuming saved playback progress from prior run.
      if (resumeGuardMs > 0 && elapsedMs < resumeGuardMs && cur > 10) {
        video.currentTime = 0;
        return;
      }
      if (maxDur > 0 && cur >= maxDur) {
        stopCapture();
        return;
      }
      if (stopBeforeEndSec > 0 && dur > 5 && cur >= dur - stopBeforeEndSec) {
        stopCapture();
      }
    });

    video.addEventListener("ended", () => {
      stopCapture();
    });

    try {
      video.currentTime = 0;
      video.playbackRate = 1.0;
      recorder.start(5000);
      await video.play();
      hbTimer = setInterval(sendHb, hbMs);
      sendHb();
    } catch (err) {
      finishing = true;
      if (hbTimer) {
        clearInterval(hbTimer);
        hbTimer = null;
      }
      if (canvasTimer) {
        clearInterval(canvasTimer);
        canvasTimer = null;
      }
      recorder.ondataavailable = null;
      recorder.onstop = null;
      try {
        if (recorder.state !== "inactive") recorder.stop();
      } catch (_) {}
      const msg = "play_failed: " + (err && err.message ? err.message : String(err));
      await postJsonWithRetry(
        serverUrl + "/heartbeat",
        { slot, lesson_key: lessonKey, authOk: true, error: msg },
        retryDelays
      );
      return { started: false, error: msg };
    }

    window.__activeCapture = {
      recorder,
      stopCapture,
      getStats: () => ({ bytesSent, chunkIdx, uploadFailed, resized }),
    };

    return {
      started: true,
      width: initW || video.videoWidth || 0,
      height: initH || video.videoHeight || 0,
      mimeType,
      sinkId: targetSink,
      chosenClarity,
      muted: video.muted,
    };
  }

  if (typeof window !== "undefined") {
    window.__startVideoCapture = startVideoCapture;
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { startVideoCapture };
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
