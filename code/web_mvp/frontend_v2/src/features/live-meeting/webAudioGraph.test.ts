import { expect, it, vi } from "vitest";
import { connectWebAudio } from "./webAudioGraph";

function input() {
  const track = Object.assign(new EventTarget(), { stop: vi.fn(), readyState: "live" });
  const stream = { getTracks: () => [track], getAudioTracks: () => [track] } as unknown as MediaStream;
  return { track, stream };
}

function graph() {
  const node = () => ({ connect: vi.fn(), disconnect: vi.fn() });
  const createGain = vi.fn(() => ({ ...node(), gain: { value: 1 } }));
  const createMediaStreamSource = vi.fn(node);
  const samples = [0.05, 0];
  let index = 0;
  const createAnalyser = vi.fn(() => {
    const channel = index++;
    return { ...node(), getFloatTimeDomainData: (buffer: Float32Array) => buffer.fill(samples[channel]) };
  });
  const context = { createMediaStreamSource, createGain, createAnalyser, createChannelMerger: node, sampleRate: 16000 } as unknown as AudioContext;
  return { context, samples, createGain, createMediaStreamSource, createAnalyser };
}

it("downmixes a single display stream at full volume without creating a microphone branch", () => {
  const { context, createGain, createMediaStreamSource, createAnalyser } = graph();
  const display = input();
  const ended = vi.fn();
  const { output, levels, dispose } = connectWebAudio(context, null, display.stream, ended);
  expect(createMediaStreamSource).toHaveBeenCalledExactlyOnceWith(display.stream);
  expect(createMediaStreamSource.mock.results[0].value.connect).toHaveBeenCalledExactlyOnceWith(output);
  expect(createGain).toHaveBeenCalledOnce();
  expect(output).toMatchObject({ channelCount: 1, channelCountMode: "explicit", gain: { value: 1 } });
  expect(createAnalyser).not.toHaveBeenCalled();
  expect(levels()).toBeUndefined();
  display.track.dispatchEvent(new Event("ended"));
  dispose();
  expect(ended).toHaveBeenCalledOnce();
  expect(display.track.stop).toHaveBeenCalledOnce();
});

it("reads independent raw levels before summation and releases both taps on loss or disposal", () => {
  const { context, samples, createMediaStreamSource, createAnalyser } = graph();
  const mic = input();
  const display = input();
  const { levels, dispose } = connectWebAudio(context, mic.stream, display.stream, vi.fn());
  for (const [index, tap] of createAnalyser.mock.results.entries()) {
    expect(createMediaStreamSource.mock.results[index].value.connect).toHaveBeenCalledWith(tap.value);
  }
  expect(levels()?.microphone).toBeCloseTo(0.3);
  expect(levels()?.display).toBe(0);
  samples.splice(0, 2, 0, 0.08);
  expect(levels()?.microphone).toBe(0);
  expect(levels()?.display).toBeCloseTo(0.48);
  mic.track.dispatchEvent(new Event("ended"));
  expect(levels()).toBeUndefined();
  expect(createAnalyser.mock.results[0].value.disconnect).toHaveBeenCalledOnce();
  expect(display.track.stop).not.toHaveBeenCalled();
  dispose();
  expect(createAnalyser.mock.results[1].value.disconnect).toHaveBeenCalledOnce();
});

it("rejects a stale display-only grant without leaving an empty graph or starting a microphone", () => {
  const { context, createMediaStreamSource } = graph();
  const display = input();
  display.track.readyState = "ended";
  expect(() => connectWebAudio(context, null, display.stream, vi.fn())).toThrow("收音已中断");
  expect(createMediaStreamSource).not.toHaveBeenCalled();
  expect(display.track.stop).toHaveBeenCalledOnce();
});
