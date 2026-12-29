import { requestMeetingAudio, stopStream, supportsWebMeetingAudio, type WebAudioMode } from "./webAudioMixer";
import { browserMicrophoneError } from "./preflightMicrophone";

export type WebInputs = { microphone: MediaStream | null; display: MediaStream };
export interface WebCapture {
  take(): WebInputs;
}

export function requestMicrophone(
  timeoutMs: number,
  inputDeviceId: string | null = null,
): Promise<MediaStream> {
  if (!navigator.mediaDevices?.getUserMedia) {
    return Promise.reject(new Error("当前浏览器不支持麦克风访问"));
  }
  return new Promise((resolve, reject) => {
    let settled = false;
    const timer = window.setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error("麦克风权限请求超时，请检查浏览器权限后重试"));
    }, timeoutMs);
    void navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        sampleRate: 16_000,
        ...(inputDeviceId ? { deviceId: { exact: inputDeviceId } } : {}),
        echoCancellation: false,
        noiseSuppression: true,
        autoGainControl: true,
      },
      video: false,
    }).then((stream) => {
      if (settled) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      settled = true;
      window.clearTimeout(timer);
      resolve(stream);
    }, (error) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      reject(error);
    });
  });
}

export function stopInputs(inputs: WebInputs) {
  stopStream(inputs.microphone);
  stopStream(inputs.display);
}

function validateInputs({ microphone, display }: WebInputs) {
  if (microphone && !microphone.getAudioTracks().some((track) => track.readyState !== "ended")) {
    throw new Error("麦克风已断开，请重新选择设备。");
  }
  if (!display.getAudioTracks().some((track) => track.readyState !== "ended")
    || display.getVideoTracks().some((track) => track.readyState === "ended")) {
    throw new Error("共享已停止，请重新共享声音或切换为仅麦克风。");
  }
}

// Begin sharing inside the original click, before any network or permission waits.
export async function acquireWebInputs(
  deviceId: string | null, signal: AbortSignal, mode: WebAudioMode,
): Promise<WebInputs> {
  if (mode === "microphone" || !supportsWebMeetingAudio()) throw new Error("当前环境不支持共享电脑声音，请切换为仅麦克风。");
  if (signal.aborted) throw new Error("共享请求已取消");
  const owned = new Set<MediaStream>();
  let closed = false;
  const hold = (stream: MediaStream) => {
    if (closed) stopStream(stream);
    else owned.add(stream);
    return stream;
  };
  let timer: number | undefined;
  const controller = new AbortController();
  const cancel = () => controller.abort();
  signal.addEventListener("abort", cancel, { once: true });
  const aborted = new Promise<never>((_, reject) => {
    controller.signal.addEventListener("abort", () => reject(new Error("共享请求已取消")), { once: true });
    timer = window.setTimeout(() => reject(new Error("等待共享声音超时，请重试或切换为仅麦克风。")), 60_000);
  });
  try {
    const share = requestMeetingAudio().then(hold);
    const mic = mode === "meeting_audio" ? null : requestMicrophone(60_000, deviceId).then(hold, (error) => {
      throw new Error(error instanceof DOMException ? browserMicrophoneError(error).message : "麦克风不可用，请检查权限和设备后重试。");
    });
    const [display, microphone] = await Promise.race([Promise.all([share, mic]), aborted]);
    if (signal.aborted) throw new Error("共享请求已取消");
    validateInputs({ microphone, display });
    owned.clear();
    return { microphone, display };
  } finally {
    window.clearTimeout(timer);
    signal.removeEventListener("abort", cancel);
    closed = true;
    owned.forEach(stopStream);
  }
}

export async function withWebCapture(
  deviceId: string | null, signal: AbortSignal, start: (capture: WebCapture) => Promise<void>,
  mode: WebAudioMode = "mic_and_meeting_audio", prepared?: WebInputs,
) {
  const inputs = prepared ?? await acquireWebInputs(deviceId, signal, mode);
  let owned = true;
  const release = () => {
    if (owned) stopInputs(inputs);
    owned = false;
  };
  signal.addEventListener("abort", release, { once: true });
  try {
    if (signal.aborted) return;
    validateInputs(inputs);
    await start({ take() {
      if (!owned) throw new Error("本次声音授权已失效，请重新开始。");
      validateInputs(inputs);
      owned = false; // The recording hook now owns the streams, including on failures.
      return inputs;
    } });
  } finally {
    signal.removeEventListener("abort", release);
    release();
  }
}
