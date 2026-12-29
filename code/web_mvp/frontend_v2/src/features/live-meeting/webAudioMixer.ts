import { resolveTauriInvoke } from "../../desktop/tauri";
import { stopStream } from "./webAudioGraph";

export { connectWebAudio, stopStream } from "./webAudioGraph";

export type WebAudioMode = "microphone" | "meeting_audio" | "mic_and_meeting_audio";

// The device label preserves the selected web mode across recovery, including
// on older servers that accept only a single mixed browser track.
export const sharedInputNames = {
  meeting_audio: "电脑声音",
  mic_and_meeting_audio: "麦克风 + 电脑声音",
};

export function savedWebMode(label: string | null | undefined): WebAudioMode {
  if (label === sharedInputNames.meeting_audio) return "meeting_audio";
  if (label === sharedInputNames.mic_and_meeting_audio) return "mic_and_meeting_audio";
  return "microphone";
}

export function supportsWebMeetingAudio(): boolean {
  return typeof window !== "undefined" && !resolveTauriInvoke()
    && typeof navigator.mediaDevices?.getDisplayMedia === "function";
}

export function sharedSurface(display: MediaStream) {
  return display.getVideoTracks()[0]?.getSettings?.().displaySurface;
}

function missingAudio(display: MediaStream) {
  const enable = "打开「同时分享系统音频」或「共享时包含系统音频」，再确认分享。";
  switch (sharedSurface(display)) {
    case "window": return "所选窗口只提供了画面。请改选「整个屏幕」，" + enable;
    case "monitor": return "这次只共享了屏幕画面。请重新选择屏幕，" + enable;
    case "browser": return "标签页未共享声音。请重新选择播放声音的标签页，打开「共享标签页音频」。";
    default: return "桌面应用请选择「整个屏幕」并开启系统音频，网页请选择对应标签页并共享音频。";
  }
}

export async function requestMeetingAudio(): Promise<MediaStream> {
  if (!supportsWebMeetingAudio()) throw new Error("当前环境不支持共享电脑声音，请切换为仅麦克风。");
  // These are chooser hints. Only the user can grant audio in the browser.
  const options: DisplayMediaStreamOptions & { preferCurrentTab: boolean; systemAudio: "include" } = {
    video: true,
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
    systemAudio: "include",
    preferCurrentTab: false,
  };
  let display: MediaStream;
  try {
    display = await navigator.mediaDevices.getDisplayMedia(options);
  } catch (error) {
    if (error instanceof DOMException && error.name === "InvalidStateError") {
      throw new Error("共享请求已过期，请回到会议页面重新发起共享。");
    }
    throw new Error("已取消或无法共享电脑声音，可重新共享，或切换为仅麦克风。");
  }

  try {
    if (!display.getAudioTracks().some((track) => track.readyState !== "ended")) {
      throw new Error("未检测到共享声音：" + missingAudio(display));
    }
    // Chromium binds audio to the display session. Never render or transmit video.
    for (const track of display.getVideoTracks()) track.enabled = false;
    return display;
  } catch (error) {
    stopStream(display);
    throw error;
  }
}
