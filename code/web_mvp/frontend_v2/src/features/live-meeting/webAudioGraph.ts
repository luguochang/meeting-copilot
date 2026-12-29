import { DualSpeechMix } from "./dualSpeechMix";
import { pcmLevel } from "./audioPcm";

export type WebAudioLevels = { microphone: number; display: number };

export function stopStream(stream: MediaStream | null | undefined): void {
  for (const track of stream?.getTracks() ?? []) {
    try { track.stop(); } catch { /* Continue releasing the remaining tracks. */ }
  }
}

function disconnect(nodes: AudioNode[]) {
  for (const node of nodes.splice(0)) {
    try { node.disconnect(); } catch { /* Already disconnected. */ }
  }
}

function monoSum(context: AudioContext) {
  const output = context.createGain();
  // The downstream worklet reads channel 0. Downmix stereo before it.
  output.channelCountMode = "explicit";
  output.channelCount = 1;
  output.channelInterpretation = "speakers";
  return output;
}

export function meter(context: AudioContext, source: AudioNode, nodes: AudioNode[]) {
  if (!context.createAnalyser) return;
  const analyser = context.createAnalyser();
  nodes.push(analyser);
  analyser.fftSize = 2048;
  const samples = new Float32Array(analyser.fftSize);
  source.connect(analyser);
  return () => {
    analyser.getFloatTimeDomainData(samples);
    return pcmLevel(samples);
  };
}

function branch(context: AudioContext, stream: MediaStream | null, onLost: () => void) {
  const nodes: AudioNode[] = [];
  let level: (() => number) | undefined;
  let live = Boolean(stream);

  function close() {
    if (!live || !stream) return;
    live = false;
    for (const track of stream.getTracks()) track.removeEventListener?.("ended", ended);
    disconnect(nodes);
    stopStream(stream);
  }

  function ended() {
    if (!live) return;
    close();
    onLost();
  }

  function connect(sum: AudioNode | null, channel: 0 | 1, dual: boolean) {
    if (!stream) return;
    const tracks = stream.getTracks();
    if (tracks.some((track) => track.readyState === "ended")) {
      ended();
      return;
    }
    for (const track of tracks) track.addEventListener?.("ended", ended, { once: true });
    const source = context.createMediaStreamSource(stream);
    nodes.push(source);
    if (!sum) return source;
    if (!dual) {
      source.connect(sum);
      return;
    }
    // ChannelMerger downmixes each input to mono, preserving the slot of a
    // disconnected source. Never collapse the two inputs before levelling.
    level = meter(context, source, nodes);
    source.connect(sum, 0, channel);
  }

  return { connect, close, read: () => live ? level?.() : undefined, active: () => live };
}

// The caller owns the AudioContext and processor. This graph owns the input tracks.
export function connectWebAudio(
  context: AudioContext,
  microphone: MediaStream | null,
  display: MediaStream | null,
  onShareEnded: () => void,
  onMicEnded?: () => void,
) {
  let sum: AudioNode | null = null;
  const dual = Boolean(microphone && display);
  const balance = dual ? new DualSpeechMix(context.sampleRate) : null;
  const mic = branch(context, microphone, () => onMicEnded?.());
  const shared = branch(context, display, onShareEnded);

  function mix(first: Float32Array, second?: Float32Array) {
    if (!balance || !second) return first;
    return balance.process(first, second);
  }

  function dispose() {
    mic.close();
    shared.close();
    if (sum) disconnect([sum]);
    sum = null;
  }

  function levels(): WebAudioLevels | undefined {
    const microphone = mic.read();
    const display = shared.read();
    return microphone === undefined || display === undefined ? undefined : { microphone, display };
  }

  try {
    if (display && !display.getAudioTracks().length) throw new Error("未检测到共享声音，请重新共享并勾选音频。");
    if (dual) sum = context.createChannelMerger(2);
    else if (display) sum = monoSum(context);
    const local = mic.connect(sum, 0, dual);
    shared.connect(sum, 1, dual);
    const output = sum ?? local;
    if (!output || !(mic.active() || shared.active())) throw new Error("收音已中断，请重新选择声音来源。");
    return { output, levels, dispose, mix, channels: dual ? 2 : 1 };
  } catch (error) {
    dispose();
    throw error;
  }
}
