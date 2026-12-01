(function () {
  if (typeof window === "undefined" || window.__xgAudioWrapped) return;
  window.__xgAudioWrapped = true;

  const DEFAULT_SINK_PATTERN = "virtual|cable|vb-audio|blackhole|uu";
  const FORBIDDEN_SINKS = new Set(["", "default", "communications"]);
  window.__mesList = window.__mesList || [];

  const OrigAC = window.AudioContext || window.webkitAudioContext;
  if (!OrigAC) return;

  function isValidNonDefaultSinkId(id) {
    if (typeof id !== "string") return false;
    const trimmed = id.trim();
    return trimmed.length > 0 && !FORBIDDEN_SINKS.has(trimmed.toLowerCase());
  }

  function muteAndPauseAllMedia() {
    try {
      if (typeof document !== "undefined" && document.querySelectorAll) {
        document.querySelectorAll("video,audio").forEach((m) => {
          try {
            m.muted = true;
            if (typeof m.pause === "function") m.pause();
          } catch (_) {}
        });
      }
    } catch (_) {}
  }

  async function resolveVirtualSink() {
    const cfg = (typeof window !== "undefined" && window.__SILENT_CAPTURE_CONFIG) || {};
    if (cfg.sinkId !== undefined) {
      return isValidNonDefaultSinkId(cfg.sinkId) ? cfg.sinkId.trim() : "";
    }
    const patternStr = cfg.sinkPattern || DEFAULT_SINK_PATTERN;
    const re = new RegExp(patternStr, "i");
    try {
      if (
        typeof navigator !== "undefined" &&
        navigator.mediaDevices &&
        typeof navigator.mediaDevices.enumerateDevices === "function"
      ) {
        const devs = await navigator.mediaDevices.enumerateDevices();
        const hit = devs.find(
          (d) =>
            d &&
            d.kind === "audiooutput" &&
            isValidNonDefaultSinkId(d.deviceId) &&
            re.test(d.label || "")
        );
        if (hit) return hit.deviceId.trim();
      }
    } catch (_) {}
    return "";
  }

  class WrappedAudioContext extends OrigAC {
    constructor(...args) {
      super(...args);
      this.__sinkError = null;
      this.__sinkBound = null;

      // Fail-closed: suspend immediately so autoplay cannot leak audio before sink binding succeeds.
      try {
        if (typeof this.suspend === "function") {
          Promise.resolve(this.suspend()).catch(() => {});
        }
      } catch (_) {}

      this.__sinkReady = (async () => {
        if (typeof super.setSinkId !== "function") {
          if (!this.__sinkBound) {
            this.__sinkError = "setSinkId_unsupported";
            muteAndPauseAllMedia();
          }
          return Boolean(this.__sinkBound);
        }
        const targetSink = await resolveVirtualSink();
        if (this.__sinkBound) return true;
        if (!isValidNonDefaultSinkId(targetSink)) {
          this.__sinkError = "virtual_sink_not_found_or_permission_denied";
          muteAndPauseAllMedia();
          return false;
        }
        try {
          await super.setSinkId(targetSink);
          if (!this.__sinkBound) {
            this.__sinkBound = targetSink;
          }
          if (typeof super.resume === "function") {
            await super.resume();
          }
          return true;
        } catch (err) {
          if (this.__sinkBound) return true;
          this.__sinkError = err && err.message ? err.message : String(err);
          muteAndPauseAllMedia();
          return false;
        }
      })();
    }

    async setSinkId(id) {
      if (!isValidNonDefaultSinkId(id)) {
        throw new Error("Refusing AudioContext.setSinkId() with empty or default audio sink");
      }
      if (typeof super.setSinkId !== "function") {
        throw new Error("setSinkId_unsupported");
      }
      const trimmed = id.trim();
      await super.setSinkId(trimmed);
      this.__sinkBound = trimmed;
      this.__sinkError = null;
      this.__sinkReady = Promise.resolve(true);
    }

    async resume() {
      if (this.__sinkReady) {
        const ok = await this.__sinkReady;
        if (!ok) {
          throw new Error("Refusing AudioContext.resume(): " + (this.__sinkError || "virtual sink unbound"));
        }
      }
      return typeof super.resume === "function" ? super.resume() : undefined;
    }

    createMediaElementSource(el) {
      const node = super.createMediaElementSource(el);
      try {
        window.__mesList.push({ ctx: this, el, node });
      } catch (_) {}
      return node;
    }
  }

  window.AudioContext = WrappedAudioContext;
  if ("webkitAudioContext" in window) {
    window.webkitAudioContext = WrappedAudioContext;
  }
})();
