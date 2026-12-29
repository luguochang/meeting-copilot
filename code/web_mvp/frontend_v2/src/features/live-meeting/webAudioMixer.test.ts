import { afterEach, expect, it, vi } from "vitest";
import { connectWebAudio, requestMeetingAudio, stopStream, supportsWebMeetingAudio } from "./webAudioMixer";

class Track extends EventTarget {
  enabled = true;
  readyState = "live";
  stop = vi.fn(() => { this.readyState = "ended"; });

  endSharing() {
    this.readyState = "ended";
    this.dispatchEvent(new Event("ended"));
  }
}

function stream(audio: Track[], video: Track[] = []) {
  return {
    getAudioTracks: () => audio,
    getVideoTracks: () => video,
    getTracks: () => [...audio, ...video],
  } as unknown as MediaStream;
}

// A minimal signal graph. Each branch has a different constant value, so
// assertions verify the actual routing and attenuation instead of call counts.
class Signal {
  inputs = new Set<Signal>();
  gain = { value: 1 };
  channelCount = 2;
  channelCountMode = "max";
  private targets = new Set<Signal>();

  constructor(private readonly value = 0) {}

  connect(target: Signal) {
    target.inputs.add(this);
    this.targets.add(target);
    return target;
  }

  disconnect() {
    this.targets.forEach((target) => target.inputs.delete(this));
    this.targets.clear();
  }

  sample(): number {
    return (this.value + Array.from(this.inputs).reduce((acc, item) => acc + item.sample(), 0)) * this.gain.value;
  }
}

function fixture() {
  const local = new Track();
  const remote = new Track();
  const video = new Track();
  const mic = stream([local]);
  const display = stream([remote], [video]);
  const context = {
    currentTime: 0.75,
    createMediaStreamSource: vi.fn((input: MediaStream) => new Signal(input === mic ? 0.8 : 0.4)),
    createGain: vi.fn(() => new Signal()),
  };
  const ended = vi.fn();
  const mix = (source: MediaStream | null = display) => {
    const { output, dispose } = connectWebAudio(context as unknown as AudioContext, mic, source, ended);
    return { output: output as unknown as Signal, dispose };
  };
  return { local, remote, video, display, context, ended, mix };
}

afterEach(() => vi.unstubAllGlobals());

it("requests audio with no voice processing and keeps the disabled video track alive", async () => {
  const { display, video, remote } = fixture();
  const getDisplayMedia = vi.fn().mockResolvedValue(display);
  vi.stubGlobal("navigator", { mediaDevices: { getDisplayMedia } });
  expect(supportsWebMeetingAudio()).toBe(true);
  expect(await requestMeetingAudio()).toBe(display);
  expect(getDisplayMedia).toHaveBeenCalledWith({
    video: true, preferCurrentTab: false,
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
  });
  expect(video.enabled).toBe(false);
  expect(video.stop).not.toHaveBeenCalled();
  expect(remote.enabled).toBe(true);
});

it("cleans up video immediately and explains how to retry without an audio track", async () => {
  const video = new Track();
  vi.stubGlobal("navigator", { mediaDevices: { getDisplayMedia: async () => stream([], [video]) } });
  await expect(requestMeetingAudio()).rejects.toThrow("未检测到共享声音：请在浏览器共享窗口左下角勾选『同时共享系统音频 / 共享标签页音频』后重试，或切换为仅麦克风");
  expect(video.stop).toHaveBeenCalledOnce();
});

it("offers a microphone-only retry when sharing is cancelled", async () => {
  const getDisplayMedia = vi.fn().mockRejectedValue(new DOMException("dismissed", "NotAllowedError"));
  vi.stubGlobal("navigator", { mediaDevices: { getDisplayMedia } });
  await expect(requestMeetingAudio()).rejects.toThrow(/取消.*仅麦克风/);
});

it("retains unattenuated microphone input when display capture is unsupported", async () => {
  vi.stubGlobal("navigator", { mediaDevices: {} });
  expect(supportsWebMeetingAudio()).toBe(false);
  await expect(requestMeetingAudio()).rejects.toThrow(/不支持.*仅麦克风/);
  const { context, mix, local } = fixture();
  const { output, dispose } = mix(null);
  expect(output.sample()).toBe(0.8);
  expect(context.createGain).not.toHaveBeenCalled();
  dispose();
  expect(local.stop).toHaveBeenCalledOnce();
});

it("does not expose browser capture in Tauri", async () => {
  const getDisplayMedia = vi.fn();
  vi.stubGlobal("navigator", { mediaDevices: { getDisplayMedia } });
  vi.stubGlobal("__TAURI_INTERNALS__", { invoke: vi.fn() });
  expect(supportsWebMeetingAudio()).toBe(false);
  await expect(requestMeetingAudio()).rejects.toThrow();
  expect(getDisplayMedia).not.toHaveBeenCalled();
});

it("sums both sources to normalized mono and releases every track on repeated dispose", () => {
  const { mix, local, remote, video, ended } = fixture();
  const { output, dispose } = mix();
  expect(output.channelCount).toBe(1);
  expect(output.channelCountMode).toBe("explicit");
  expect(output.sample()).toBeCloseTo(0.6);
  dispose();
  dispose();
  expect(output.sample()).toBe(0);
  for (const track of [local, remote, video]) expect(track.stop).toHaveBeenCalledOnce();
  remote.endSharing();
  expect(ended).not.toHaveBeenCalled();
});

it.each(["audio", "video", "before connection"])("continues the microphone when sharing ends via %s", (when) => {
  const { mix, local, remote, video, ended } = fixture();
  if (when === "before connection") remote.endSharing();
  const { output, dispose } = mix();
  if (when === "video") video.endSharing();
  else remote.endSharing();
  video.endSharing();
  expect(ended).toHaveBeenCalledOnce();
  expect(local.stop).not.toHaveBeenCalled();
  expect(video.stop).toHaveBeenCalledOnce();
  expect(remote.stop).toHaveBeenCalledOnce();
  expect(output.sample()).toBeCloseTo(0.8);
  dispose();
  expect(local.stop).toHaveBeenCalledOnce();
  expect(video.stop).toHaveBeenCalledOnce();
});

it("removes a lost microphone and restores the meeting branch to full gain", () => {
  const { mix, local, remote, video } = fixture();
  const { output, dispose } = mix();
  local.endSharing();
  expect(output.sample()).toBeCloseTo(0.4);
  expect(remote.stop).not.toHaveBeenCalled();
  expect(video.stop).not.toHaveBeenCalled();
  dispose();
  expect(output.sample()).toBe(0);
});

it("cleans up both streams when Web Audio cannot build the second branch", () => {
  const { context, mix, local, remote, video, ended } = fixture();
  context.createMediaStreamSource.mockImplementationOnce(() => new Signal()).mockImplementationOnce(() => {
    throw new Error("source failed");
  });
  expect(() => mix()).toThrow("source failed");
  for (const track of [local, remote, video]) expect(track.stop).toHaveBeenCalledOnce();
  expect(ended).not.toHaveBeenCalled();
});
it("ramps the gain on a live AudioParam when sharing ends", () => {
  const { context, mix, remote } = fixture();
  const { output, dispose } = mix();
  const [microphone] = output.inputs;
  const setTargetAtTime = vi.fn();
  Object.assign(microphone.gain, { setTargetAtTime });
  remote.endSharing();
  expect(setTargetAtTime).toHaveBeenCalledWith(1, context.currentTime, expect.any(Number));
  expect(output.inputs.size).toBe(1);
  dispose();
});

it("continues releasing tracks even after a detached track rejects stop", () => {
  const broken = new Track();
  const video = new Track();
  broken.stop.mockImplementation(() => { throw new Error("detached"); });
  stopStream(stream([broken], [video]));
  expect(video.stop).toHaveBeenCalledOnce();
});

it("suggests trying the start button again if the user activation expired", async () => {
  const getDisplayMedia = vi.fn().mockRejectedValue(new DOMException("inactive", "InvalidStateError"));
  vi.stubGlobal("navigator", { mediaDevices: { getDisplayMedia } });
  await expect(requestMeetingAudio()).rejects.toThrow(/再次点击开始会议/);
});
