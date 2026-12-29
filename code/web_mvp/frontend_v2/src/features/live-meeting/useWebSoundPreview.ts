import { useCallback, useEffect, useRef, useState } from "react";
import { meter, type WebAudioLevels } from "./webAudioGraph";
import { sharedSurface, type WebAudioMode } from "./webAudioMixer";
import { acquireWebInputs, stopInputs, type WebInputs } from "./webCapture";

interface PreviewLevels extends WebAudioLevels {
  surface: string;
  microphoneLabel: string;
  heardDisplay: boolean;
  heardMicrophone: boolean;
}

export const PREVIEW_AUDIBLE_LEVEL = 0.012;

function sourceLabel(display: MediaStream) {
  switch (sharedSurface(display)) {
    case "browser": return "标签页";
    case "window": return "应用窗口";
    case "monitor": return "整个屏幕";
    default: return "电脑声音";
  }
}

// The preview has no speaker, recorder or network output. On handoff only
// the analysers are discarded; the granted streams go to the worklet.
function monitor(inputs: WebInputs, signal: AbortSignal, update: (levels: PreviewLevels) => void, fail: (message: string) => void) {
  const context = new AudioContext();
  const nodes: AudioNode[] = [];
  signal.addEventListener("abort", () => {
    nodes.forEach(node => node.disconnect?.());
    void context.close().catch(() => {});
  }, { once: true });

  const observe = (stream: MediaStream, message: string) => {
    for (const track of stream.getTracks()) {
      track.addEventListener?.("ended", () => fail(message), { signal });
      if (track.readyState === "ended") throw new Error(message);
    }
    const source = context.createMediaStreamSource(stream);
    nodes.push(source);
    return meter(context, source, nodes);
  };
  const readDisplay = observe(inputs.display, "共享已停止，请重新共享电脑声音。");
  const readMic = inputs.microphone && observe(inputs.microphone, "麦克风已断开，请重新选择设备。");
  const mic = inputs.microphone?.getAudioTracks()[0];
  const microphoneLabel = mic?.label?.trim() ?? "";
  const surface = sourceLabel(inputs.display);
  let heardDisplay = false;
  let heardMicrophone = false;
  let micFrames = 0;
  const sample = () => {
    const display = readDisplay?.() ?? 0;
    const microphone = mic?.muted ? 0 : readMic?.() ?? 0;
    heardDisplay ||= display >= PREVIEW_AUDIBLE_LEVEL;
    // Ignore a single click or permission chime, but remember speech across normal pauses.
    micFrames = microphone >= PREVIEW_AUDIBLE_LEVEL ? micFrames + 1 : 0;
    heardMicrophone = !mic?.muted && (heardMicrophone || micFrames >= 2);
    update({ surface, display, microphone, microphoneLabel, heardDisplay, heardMicrophone });
  };
  if (context.state === "suspended") {
    const timeout = window.setTimeout(() => fail("音量检查未能启动，请重新共享。"), 5_000);
    signal.addEventListener("abort", () => window.clearTimeout(timeout), { once: true });
    void context.resume().then(() => window.clearTimeout(timeout), () => fail("无法检查音量，请重试。"));
  }
  const timer = window.setInterval(sample, 100);
  signal.addEventListener("abort", () => window.clearInterval(timer), { once: true });
  sample();
}

export function useWebSoundPreview(
  open: boolean, mode: WebAudioMode, deviceId: string | null, setError: (message: string | null) => void,
  refreshMicrophones: (track: MediaStreamTrack, signal: AbortSignal) => Promise<void>,
) {
  const active = useRef<{ controller: AbortController; inputs?: WebInputs } | null>(null);
  const [levels, setLevels] = useState<PreviewLevels | null>(null);
  const [checking, setChecking] = useState(false);
  const detach = useCallback(() => {
    const session = active.current;
    active.current = null;
    session?.controller.abort();
    setChecking(false);
    setLevels(null);
    return session?.inputs;
  }, []);
  const stop = useCallback(() => {
    const inputs = detach();
    if (inputs) stopInputs(inputs);
  }, [detach]);
  useEffect(() => {
    window.addEventListener("pagehide", stop);
    return () => {
      window.removeEventListener("pagehide", stop);
      stop();
    };
  }, [mode, open, stop]);

  async function check() {
    if (!open || mode === "microphone" || active.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    active.current = { controller };
    setChecking(true);
    setError(null);
    const fail = (message: string) => {
      if (signal.aborted) return;
      stop();
      setError(message);
    };
    try {
      const inputs = await acquireWebInputs(deviceId, signal, mode);
      if (signal.aborted) return stopInputs(inputs);
      active.current = { controller, inputs };
      monitor(inputs, signal, setLevels, fail);
      const mic = inputs.microphone?.getAudioTracks()[0];
      if (mic) void refreshMicrophones(mic, signal);
      setChecking(false);
    } catch (error) {
      fail(error instanceof Error ? error.message : "无法检查共享声音，请重试。");
    }
  }

  return { levels, checking, check, stop, detach };
}
