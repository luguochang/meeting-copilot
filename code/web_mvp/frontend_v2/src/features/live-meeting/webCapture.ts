import { requestMeetingAudio, stopStream, supportsWebMeetingAudio } from "./webAudioMixer";
import { browserMicrophoneError } from "./preflightMicrophone";

export type WebInputs = { microphone: MediaStream; display: MediaStream };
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

// Both permission requests must begin inside the original click. Waiting for
// a mic probe or network round trip can consume Chromium's transient activation.
export async function withWebCapture(
  deviceId: string | null, signal: AbortSignal, start: (capture: WebCapture) => Promise<void>,
) {
  if (!supportsWebMeetingAudio()) throw new Error("当前环境不支持共享会议声音，请切换为仅麦克风。");
  if (signal.aborted) return;
  const owned = new Set<MediaStream>();
  let closed = false;
  const release = () => {
    closed = true;
    owned.forEach(stopStream);
    owned.clear();
  };
  const hold = (stream: MediaStream) => {
    if (closed) stopStream(stream);
    else owned.add(stream);
    return stream;
  };
  let timer: number | undefined;
  const controller = new AbortController();
  const cancel = () => { release(); controller.abort(); };
  signal.addEventListener("abort", cancel, { once: true });
  try {
    const aborted = new Promise<never>((_, reject) => {
      controller.signal.addEventListener("abort", () => reject(new Error("共享请求已取消")), { once: true });
      timer = window.setTimeout(() => reject(new Error("等待共享声音超时，请重试或切换为仅麦克风。")), 60_000);
    });
    const mic = requestMicrophone(60_000, deviceId).catch((error) => {
      throw new Error(error instanceof DOMException ? browserMicrophoneError(error).message : "麦克风不可用，请检查权限和设备后重试。");
    });
    const both = Promise.all([mic.then(hold), requestMeetingAudio().then(hold)]);
    const [microphone, display] = await Promise.race([both, aborted]);
    window.clearTimeout(timer);
    if (closed) return;
    if (!microphone.getAudioTracks().some((track) => track.readyState !== "ended")) {
      throw new Error("麦克风已断开，请重新选择设备。");
    }
    if (!display.getAudioTracks().some((track) => track.readyState !== "ended")) {
      throw new Error("共享已停止，请重新共享声音或切换为仅麦克风。");
    }
    await start({ take() {
      if (closed || !owned.size) throw new Error("本次声音授权已失效，请重新开始。");
      owned.clear(); // The recording hook now owns both streams, including on failures.
      return { microphone, display };
    } });
  } finally {
    window.clearTimeout(timer);
    signal.removeEventListener("abort", cancel);
    release();
  }
}
