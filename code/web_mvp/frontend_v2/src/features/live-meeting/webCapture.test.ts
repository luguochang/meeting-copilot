import { afterEach, expect, it, vi } from "vitest";
import { acquireWebInputs, withWebCapture } from "./webCapture";

function inputs() {
  const mic = { stop: vi.fn(), readyState: "live" };
  const shared = { stop: vi.fn(), readyState: "live" };
  const video = { stop: vi.fn(), enabled: true };
  const microphone = { getTracks: () => [mic], getAudioTracks: () => [mic] };
  const display = { getTracks: () => [video, shared], getVideoTracks: () => [video], getAudioTracks: () => [shared] };
  const devices = {
    getUserMedia: vi.fn().mockResolvedValue(microphone),
    getDisplayMedia: vi.fn().mockResolvedValue(display),
  };
  Object.defineProperty(navigator, "mediaDevices", { value: devices, configurable: true });
  return { devices, display, microphone, shared, mic, video, controller: new AbortController() };
}

afterEach(() => {
  vi.useRealTimers();
  Reflect.deleteProperty(navigator, "mediaDevices");
});

it("keeps the activation and transfers both inputs once without another microphone request", async () => {
  const { devices, microphone, display, mic, shared, video, controller } = inputs();
  const called = withWebCapture("usb", controller.signal, async (capture) => {
    expect(capture.take()).toEqual({ microphone, display });
    expect(() => capture.take()).toThrow();
  });
  expect(devices.getDisplayMedia).toHaveBeenCalledOnce();
  await called;
  expect(devices.getUserMedia).toHaveBeenCalledOnce();
  expect(devices.getUserMedia.mock.calls[0][0].audio.deviceId).toEqual({ exact: "usb" });
  expect(video.enabled).toBe(false);
  for (const track of [mic, shared, video]) expect(track.stop).not.toHaveBeenCalled();
});

it("never asks for microphone permission for computer-only direct start", async () => {
  const { devices, controller, display } = inputs();
  const taken = vi.fn();
  await withWebCapture("usb", controller.signal, async capture => { taken(capture.take()); }, "meeting_audio");
  expect(taken).toHaveBeenCalledWith({ display, microphone: null });
  expect(devices.getUserMedia).not.toHaveBeenCalled();
});

it("rejects ended preview tracks before creation without a second chooser or mic fallback", async () => {
  const { controller, devices, video, shared } = inputs();
  const pair = await acquireWebInputs(null, controller.signal, "meeting_audio");
  shared.readyState = "ended";
  const start = vi.fn();
  await expect(withWebCapture(null, controller.signal, start, "meeting_audio", pair)).rejects.toThrow("共享已停止");
  expect(start).not.toHaveBeenCalled();
  expect(devices.getDisplayMedia).toHaveBeenCalledOnce();
  expect(devices.getUserMedia).not.toHaveBeenCalled();
  expect(video.stop).toHaveBeenCalledOnce();
});

it("releases both sources when preparation fails before capture handoff", async () => {
  const { mic, shared, video, controller } = inputs();
  await expect(withWebCapture(null, controller.signal, async () => { throw new Error("blocked"); })).rejects.toThrow("blocked");
  for (const track of [mic, shared, video]) expect(track.stop).toHaveBeenCalledOnce();
});

it("stops a late display grant when a page closes during the chooser", async () => {
  const { devices, mic, display, video, shared, controller } = inputs();
  let resolve!: (stream: unknown) => void;
  devices.getDisplayMedia.mockReturnValue(new Promise((done) => { resolve = done; }));
  const start = vi.fn();
  const pending = withWebCapture(null, controller.signal, start);
  controller.abort();
  await expect(pending).rejects.toThrow();
  resolve(display);
  await vi.waitFor(() => expect(video.stop).toHaveBeenCalledOnce());
  expect(mic.stop).toHaveBeenCalledOnce();
  expect(shared.stop).toHaveBeenCalledOnce();
  expect(start).not.toHaveBeenCalled();
});

it("bounds an unanswered share prompt without creating a meeting or leaking a mic", async () => {
  vi.useFakeTimers();
  const { devices, mic, controller } = inputs();
  devices.getDisplayMedia.mockReturnValue(new Promise(() => {}));
  const start = vi.fn();
  const failed = expect(withWebCapture(null, controller.signal, start)).rejects.toThrow("等待共享声音超时");
  await vi.advanceTimersByTimeAsync(60_000);
  await failed;
  expect(mic.stop).toHaveBeenCalledOnce();
  expect(start).not.toHaveBeenCalled();
});
