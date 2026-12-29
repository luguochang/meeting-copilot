import { resolveTauriInvoke } from "../../desktop/tauri";

export type WebAudioMode = "microphone" | "mic_and_meeting_audio";

const NO_AUDIO = "未检测到共享声音：请在浏览器共享窗口左下角勾选『同时共享系统音频 / 共享标签页音频』后重试，或切换为仅麦克风";

export function supportsWebMeetingAudio(): boolean {
  return typeof window !== "undefined" && !resolveTauriInvoke()
    && typeof navigator.mediaDevices?.getDisplayMedia === "function";
}

export function stopStream(stream: MediaStream | null | undefined): void {
  for (const track of stream?.getTracks() ?? []) {
    try { track.stop(); } catch { /* Continue releasing the remaining tracks. */ }
  }
}

export async function requestMeetingAudio(): Promise<MediaStream> {
  if (!supportsWebMeetingAudio()) throw new Error("当前环境不支持共享会议声音，请切换为仅麦克风。");
  const options: DisplayMediaStreamOptions & { preferCurrentTab: boolean } = {
    video: true,
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
    preferCurrentTab: false,
  };
  let display: MediaStream;
  try {
    display = await navigator.mediaDevices.getDisplayMedia(options);
  } catch (error) {
    if (error instanceof DOMException && error.name === "InvalidStateError") {
      throw new Error("共享请求已过期，请回到会议页面再次点击开始会议，或切换为仅麦克风。");
    }
    throw new Error("已取消或无法共享会议声音，请重试并勾选「共享音频」，或切换为仅麦克风。");
  }

  try {
    if (!display.getAudioTracks().some((track) => track.readyState !== "ended")) throw new Error(NO_AUDIO);
    // Chromium binds audio to the display session. Keep video alive but never render or transmit it.
    for (const track of display.getVideoTracks()) track.enabled = false;
    return display;
  } catch (error) {
    stopStream(display);
    throw error;
  }
}

function disconnect(nodes: AudioNode[]) {
  for (const node of nodes.splice(0)) {
    try { node.disconnect(); } catch { /* Already disconnected. */ }
  }
}

function branch(context: AudioContext, stream: MediaStream, sum: AudioNode, nodes: AudioNode[]) {
  const source = context.createMediaStreamSource(stream);
  nodes.push(source);
  const gain = context.createGain();
  nodes.push(gain);
  // Two full-scale inputs can safely coincide, even when perfectly correlated.
  gain.gain.value = 0.5;
  source.connect(gain);
  gain.connect(sum);
  return gain.gain;
}

function monoSum(context: AudioContext, nodes: AudioNode[]) {
  const output = context.createGain();
  nodes.push(output);
  // The downstream worklet reads channel 0. Downmix both stereo channels before it.
  output.channelCountMode = "explicit";
  output.channelCount = 1;
  output.channelInterpretation = "speakers";
  return output;
}

function restoreGain(context: AudioContext, gain?: AudioParam) {
  if (gain?.setTargetAtTime) gain.setTargetAtTime(1, context.currentTime, 0.012);
  else if (gain) gain.value = 1;
}

function watchMicrophone(stream: MediaStream, onEnded: () => void) {
  const track = stream.getAudioTracks?.()[0];
  if (track?.readyState === "ended") onEnded();
  else track?.addEventListener?.("ended", onEnded, { once: true });
  return () => track?.removeEventListener?.("ended", onEnded);
}

function connectShare(
  context: AudioContext, display: MediaStream, output: AudioNode, shared: AudioNode[], onEnded: () => void,
) {
  const tracks = display.getTracks();
  if (tracks.some((track) => track.readyState === "ended")) {
    onEnded();
    return;
  }
  const gain = branch(context, display, output, shared);
  for (const track of tracks) track.addEventListener("ended", onEnded);
  return gain;
}

// The caller owns the AudioContext and processor. This graph owns the input tracks.
export function connectWebAudio(
  context: AudioContext,
  microphone: MediaStream,
  display: MediaStream | null,
  onShareEnded: () => void,
  onMicEnded?: () => void,
): { output: AudioNode; dispose(): void } {
  const outputNodes: AudioNode[] = [];
  const local: AudioNode[] = [];
  const shared: AudioNode[] = [];
  let micGain: AudioParam | undefined;
  let sharedGain: AudioParam | undefined;
  let unwatch: (() => void) | undefined;
  let sharing = Boolean(display);
  let disposed = false;

  function closeShare() {
    if (!sharing) return;
    sharing = false;
    for (const track of display?.getTracks() ?? []) track.removeEventListener("ended", handleEnded);
    disconnect(shared);
    stopStream(display);
  }

  function handleEnded() {
    if (disposed || !sharing) return;
    closeShare();
    restoreGain(context, micGain);
    onShareEnded();
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    unwatch?.();
    closeShare();
    disconnect(local);
    disconnect(outputNodes);
    stopStream(microphone);
  }

  try {
    if (display && !display.getAudioTracks().length) throw new Error(NO_AUDIO);
    const output = display ? monoSum(context, outputNodes) : context.createMediaStreamSource(microphone);
    if (display) {
      micGain = branch(context, microphone, output, local);
      sharedGain = connectShare(context, display, output, shared, handleEnded);
    } else local.push(output);
    unwatch = watchMicrophone(microphone, () => {
      disconnect(local);
      if (sharing) restoreGain(context, sharedGain);
      onMicEnded?.();
    });
    return { output, dispose };
  } catch (error) {
    dispose();
    throw error;
  }
}
