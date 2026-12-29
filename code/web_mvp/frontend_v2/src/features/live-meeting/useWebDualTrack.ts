import { useBrowserMicrophone, type BrowserMicrophoneController, type BrowserMicrophoneState } from "./useBrowserMicrophone";
import { stopInputs } from "./webCapture";

function combine(mic: BrowserMicrophoneState, pc: BrowserMicrophoneState): BrowserMicrophoneState {
  const micEnded = Boolean(mic.micEnded || mic.phase === "error");
  const shareEnded = Boolean(pc.shareEnded || pc.phase === "error");
  const bothLost = micEnded && shareEnded;
  const active = [mic, pc].filter((_, index) => !(index ? shareEnded : micEnded));
  const base = active.find(s => s.phase === "recording" || s.phase === "paused") ?? active[0] ?? mic;
  const warnings = [mic.recordingWarning && "麦克风：" + mic.recordingWarning,
    pc.recordingWarning && "电脑声音：" + pc.recordingWarning].filter(Boolean).join("；");
  const partial = active.map(s => s.activePartial).filter(p => p != null)
    .sort((a, b) => b.updatedAtMs - a.updatedAtMs)[0];
  const lost = bothLost ? "两路收音均已中断，请重新授权并恢复录音。" : null;
  const isDual = micEnded === shareEnded;
  const confirmed = active.map(s => s.confirmedDurationMs);
  return {
    ...base, micEnded, shareEnded,
    phase: bothLost ? "error" : base.phase,
    captureInterrupted: bothLost,
    error: lost ?? (warnings || base.error),
    recordingWarning: warnings || null,
    statusMessage: lost ?? (warnings || base.statusMessage),
    confirmedDurationMs: confirmed.length && confirmed.every(n => n != null) ? Math.min(...confirmed) : null,
    webAudioMode: isDual ? "mic_and_meeting_audio" : micEnded ? "meeting_audio" : "microphone",
    sourceLevels: { microphone: mic.inputLevel, display: pc.inputLevel },
    inputLevel: Math.max(mic.inputLevel, pc.inputLevel),
    elapsedMs: Math.max(mic.elapsedMs ?? 0, pc.elapsedMs ?? 0),
    activePartial: partial ?? null,
    droppedFrames: mic.droppedFrames + pc.droppedFrames,
    asrReady: active.length > 0 && active.every(s => s.asrReady),
    recordingOnly: active.some(s => s.recordingOnly),
    bufferingAudio: active.some(s => s.bufferingAudio),
  };
}

// A single recognizer cannot separate simultaneous voices. Both controllers share
// the meeting and clock origin, but own their PCM, reconnects and final receipts.
export function useWebDualTrack(mic: BrowserMicrophoneController, asrBaseUrl?: string): BrowserMicrophoneController {
  const pc = useBrowserMicrophone({ asrBaseUrl });
  return {
    state: combine(mic.state, pc.state),
    inputSource: "dual_track",
    async start(id, options) {
      const pair = options?.webCapture?.take();
      if (!pair?.microphone) {
        if (pair) stopInputs(pair);
        throw new Error("需要同时授权麦克风和电脑声音，请重新选择收音方式。");
      }
      const results = await Promise.allSettled([
        mic.start(id, { grantedInput: { kind: "microphone", stream: pair.microphone } }),
        pc.start(id, { grantedInput: { kind: "system_audio", stream: pair.display } }),
      ]);
      if (results[0].status === "rejected" && results[1].status === "rejected") {
        stopInputs(pair);
        throw results[0].reason;
      }
    },
    togglePause() {
      mic.togglePause();
      pc.togglePause();
    },
    async end() {
      await Promise.all([mic.end(), pc.end()]);
    },
    acknowledgeCommitted(segmentIds) {
      const ids = Array.from(segmentIds);
      mic.acknowledgeCommitted(ids);
      pc.acknowledgeCommitted(ids);
    },
  };
}
