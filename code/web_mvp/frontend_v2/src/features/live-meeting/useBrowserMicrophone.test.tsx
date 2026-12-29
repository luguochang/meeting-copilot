import { act, renderHook, waitFor } from "@testing-library/react";
import { useMeetingMicrophone } from "./useMeetingMicrophone";
import { useBrowserMicrophone } from "./useBrowserMicrophone";

class FakeTrack extends EventTarget {
  readonly kind = "audio";
  stop = vi.fn();
}

class FakeMediaStream {
  readonly track = new FakeTrack();
  getAudioTracks() { return this.getTracks(); }
  getTracks() {
    return [this.track] as unknown as MediaStreamTrack[];
  }
}

class FakeNode {
  connect = vi.fn();
  disconnect = vi.fn();
}

class FakeScriptProcessor extends FakeNode {
  onaudioprocess: ((event: AudioProcessingEvent) => void) | null = null;

  emit(samples: Float32Array, desktop?: Float32Array) {
    this.onaudioprocess?.({
      inputBuffer: { numberOfChannels: desktop ? 2 : 1, getChannelData: (i: number) => i === 1 ? desktop : samples },
    } as unknown as AudioProcessingEvent);
  }
}

class FakeAudioContext {
  static instances: FakeAudioContext[] = [];
  static latest: FakeAudioContext | null = null;
  static resumeImplementation: (() => Promise<void>) | null = null;
  static workletImplementation: (() => Promise<void>) | null = null;
  readonly sampleRate = 16_000;
  readonly destination = new FakeNode() as unknown as AudioDestinationNode;
  readonly audioWorklet = {
    addModule: vi.fn(() => FakeAudioContext.workletImplementation?.()
      ?? Promise.reject(new Error("worklet unavailable"))),
  };
  readonly source = new FakeNode();
  readonly processor = new FakeScriptProcessor();
  readonly gain = Object.assign(new FakeNode(), { gain: { value: 1 } });
  resume = vi.fn(() => FakeAudioContext.resumeImplementation?.() ?? Promise.resolve());
  close = vi.fn().mockResolvedValue(undefined);
  createMediaStreamSource = vi.fn(() => this.source as unknown as MediaStreamAudioSourceNode);
  createScriptProcessor = vi.fn(() => this.processor as unknown as ScriptProcessorNode);
  createChannelMerger = vi.fn(() => new FakeNode());
  createGain = vi.fn(() => this.gain as unknown as GainNode);

  constructor() {
    FakeAudioContext.instances.push(this);
    FakeAudioContext.latest = this;
  }
}

class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];
  static latest: FakeWebSocket | null = null;

  readonly url: string;
  readyState = FakeWebSocket.CONNECTING;
  bufferedAmount = 0;
  binaryType: BinaryType = "blob";
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  send = vi.fn();

  constructor(url: string | URL) {
    this.url = String(url);
    FakeWebSocket.instances.push(this);
    FakeWebSocket.latest = this;
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }

  message(payload: Record<string, unknown>) {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(payload) }));
  }

  close = vi.fn(() => {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.(new CloseEvent("close", { code: 1000 }));
  });
}

async function flushMicrotasks(turns = 10) {
  await act(async () => {
    for (let index = 0; index < turns; index += 1) await Promise.resolve();
  });
}

async function startAndOpen(start: () => Promise<void>): Promise<FakeWebSocket> {
  let startPromise!: Promise<void>;
  act(() => {
    startPromise = start();
  });
  await flushMicrotasks();
  const socket = FakeWebSocket.latest;
  expect(socket).not.toBeNull();
  act(() => socket!.open());
  await act(async () => startPromise);
  return socket!;
}

describe("useBrowserMicrophone", () => {
  const stream = new FakeMediaStream();

  beforeEach(() => {
    vi.clearAllMocks();
    FakeAudioContext.instances.length = FakeWebSocket.instances.length = 0;
    FakeAudioContext.latest = null;
    FakeAudioContext.resumeImplementation = null;
    FakeAudioContext.workletImplementation = null;
    FakeWebSocket.latest = null;
    vi.stubGlobal("WebSocket", FakeWebSocket);
    vi.stubGlobal("AudioContext", FakeAudioContext);
    Object.defineProperty(window, "AudioWorkletNode", { configurable: true, value: undefined });
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue(stream) },
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("streams real Float32 microphone frames and projects one live partial", async () => {
    const { result } = renderHook(() => useBrowserMicrophone({ asrBaseUrl: "http://127.0.0.1:8765" }));

    const socket = await startAndOpen(() => result.current.start("rec_test"));
    expect(socket.url).toBe("ws://127.0.0.1:8765/live/asr/stream/ws/rec_test?audio_source=browser_live_mic&capture_epoch=1&transport_handshake=1");

    act(() => {
      socket.message({ event_type: "asr_starting" });
      socket.message({ event_type: "asr_ready", ready: true });
      FakeAudioContext.latest!.processor.emit(new Float32Array(9_600).fill(0.2));
      socket.message({
        event_type: "partial",
        segment_id: "segment-1",
        normalized_text: "正在讨论发布计划",
      });
    });

    await waitFor(() => expect(result.current.state.phase).toBe("recording"));
    expect(socket.send).toHaveBeenCalledWith(expect.any(ArrayBuffer));
    expect(result.current.state.activePartial?.text).toBe("正在讨论发布计划");

    act(() => socket.message({
      event_type: "final",
      segment_id: "segment-1",
      normalized_text: "正在讨论发布计划。",
    }));
    expect(result.current.state.activePartial?.text).toBe("正在讨论发布计划。");

    act(() => result.current.acknowledgeCommitted(["segment-1"]));
    expect(result.current.state.activePartial).toBeNull();
  });

  it("accepts the explicit transport handshake before the browser open callback", async () => {
    const { result } = renderHook(() => useBrowserMicrophone());
    let startPromise!: Promise<void>;
    act(() => {
      startPromise = result.current.start("rec_transport_handshake");
    });
    await flushMicrotasks();
    const socket = FakeWebSocket.latest!;
    expect(socket).not.toBeNull();

    act(() => socket.message({ event_type: "asr_transport_ready", ready: true }));
    await act(async () => startPromise);

    expect(result.current.state.error).toBeNull();
    expect(result.current.state.phase).toBe("starting");
  });

  it("rejects a remote ASR target before requesting microphone permission or opening a socket", async () => {
    const { result } = renderHook(() => useBrowserMicrophone({ asrBaseUrl: "https://api.example.test" }));

    await expect(act(async () => result.current.start("rec_private"))).rejects.toThrow(
      "浏览器麦克风只能连接本机会议服务",
    );

    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    expect(FakeWebSocket.latest).toBeNull();
  });

  it("times out a browser permission request, stops a late stream, and can retry", async () => {
    vi.useFakeTimers();
    let resolveLateStream!: (value: MediaStream) => void;
    vi.mocked(navigator.mediaDevices.getUserMedia).mockReturnValueOnce(
      new Promise<MediaStream>((resolve) => {
        resolveLateStream = resolve;
      }),
    );
    const { result } = renderHook(() => useBrowserMicrophone({ permissionTimeoutMs: 100 }));
    let startPromise!: Promise<void>;
    act(() => {
      startPromise = result.current.start("rec_permission_timeout");
    });
    const rejection = expect(startPromise).rejects.toThrow("麦克风权限请求超时");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(101);
    });
    await rejection;
    expect(result.current.state.phase).toBe("error");

    const lateTrack = new FakeTrack();
    await act(async () => {
      resolveLateStream({ getTracks: () => [lateTrack] } as unknown as MediaStream);
      await Promise.resolve();
    });
    expect(lateTrack.stop).toHaveBeenCalledOnce();

    const retrySocket = await startAndOpen(() => result.current.start("rec_permission_retry"));
    expect(retrySocket.url).toContain("/rec_permission_retry?");
    expect(result.current.state.phase).toBe("starting");
    expect(result.current.state.error).toBeNull();
  });

  it("times out a suspended AudioContext instead of hanging microphone startup", async () => {
    vi.useFakeTimers();
    FakeAudioContext.resumeImplementation = () => new Promise<void>(() => {});
    Object.defineProperty(FakeAudioContext.prototype, "state", {
      configurable: true,
      get: () => "suspended",
    });
    const { result } = renderHook(() => useBrowserMicrophone({ audioContextTimeoutMs: 100 }));
    let startPromise!: Promise<void>;
    act(() => {
      startPromise = result.current.start("rec_audio_context_timeout");
    });
    const rejection = expect(startPromise).rejects.toThrow("麦克风音频上下文启动超时");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(101);
    });
    await rejection;
    expect(result.current.state.phase).toBe("error");
    expect(stream.track.stop).toHaveBeenCalled();
    expect(FakeAudioContext.latest?.close).toHaveBeenCalled();
  });

  it("falls back to ScriptProcessor when the AudioWorklet module load stays pending", async () => {
    vi.useFakeTimers();
    FakeAudioContext.workletImplementation = () => new Promise<void>(() => {});
    vi.stubGlobal("AudioWorkletNode", class FakeAudioWorkletNode {});
    const { result } = renderHook(() => useBrowserMicrophone({
      audioWorkletLoadTimeoutMs: 100,
      socketOpenTimeoutMs: 1_000,
    }));
    let startPromise!: Promise<void>;
    act(() => {
      startPromise = result.current.start("rec_worklet_timeout");
    });
    await flushMicrotasks();
    expect(result.current.state.statusMessage).toBe("麦克风权限已通过，正在初始化音频采集");
    expect(FakeAudioContext.latest?.audioWorklet.addModule).toHaveBeenCalledOnce();
    expect(FakeWebSocket.latest).toBeNull();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(101);
    });
    await flushMicrotasks();
    expect(FakeAudioContext.latest?.createScriptProcessor).toHaveBeenCalledOnce();
    const socket = FakeWebSocket.latest!;
    expect(socket).not.toBeNull();
    act(() => socket.open());
    await act(async () => startPromise);

    expect(result.current.state.phase).toBe("starting");
    expect(stream.track.stop).not.toHaveBeenCalled();
  });

  it("fails and releases microphone resources when the first WebSocket never opens", async () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useBrowserMicrophone({ socketOpenTimeoutMs: 100 }));
    let startPromise!: Promise<void>;
    act(() => {
      startPromise = result.current.start("rec_socket_timeout");
    });
    const rejection = expect(startPromise).rejects.toThrow("实时识别服务连接超时");
    await flushMicrotasks();
    const socket = FakeWebSocket.latest!;
    expect(socket).not.toBeNull();
    expect(socket.readyState).toBe(FakeWebSocket.CONNECTING);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(101);
    });
    await rejection;

    expect(result.current.state.phase).toBe("error");
    expect(result.current.state.error).toContain("实时识别服务连接超时");
    expect(stream.track.stop).toHaveBeenCalled();
    expect(FakeAudioContext.latest?.close).toHaveBeenCalled();
    expect(socket.close).toHaveBeenCalledOnce();
  });

  it("shows a recording in progress while the accepted stream buffers the first words", async () => {
    const { result } = renderHook(() => useBrowserMicrophone());
    const socket = await startAndOpen(() => result.current.start("rec_cold"));
    act(() => {
      socket.message({ event_type: "asr_starting" });
      FakeAudioContext.latest!.processor.emit(new Float32Array(9_600).fill(0.2));
    });
    expect(socket.send).toHaveBeenCalledWith(expect.any(ArrayBuffer));
    expect(result.current.state).toMatchObject({ phase: "recording", asrReady: false, bufferingAudio: true });
    act(() => socket.message({ event_type: "asr_ready", ready: true }));
    expect(result.current.state).toMatchObject({ phase: "recording", asrReady: true, bufferingAudio: false });
  });

  it("keeps sending audio when the recognizer switches to recording only", async () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useBrowserMicrophone({ asrReadyTimeoutMs: 100 }));
    const socket = await startAndOpen(() => result.current.start("rec_pending_asr"));
    act(() => {
      socket.message({ event_type: "asr_starting" });
      socket.message({ event_type: "asr_recording_only", error_code: "asr_ready_buffer_overflow", ready: false });
      FakeAudioContext.latest!.processor.emit(new Float32Array(9_600).fill(0.2));
    });
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    expect(socket.close).not.toHaveBeenCalled();
    expect(socket.send).toHaveBeenCalledWith(expect.any(ArrayBuffer));
    expect(result.current.state).toMatchObject({
      phase: "recording", recordingOnly: true, asrReady: false, statusMessage: "录音中，转写待补",
    });
    await act(async () => {
      const saving = result.current.end();
      expect(socket.send).toHaveBeenLastCalledWith("END");
      socket.message({ event_type: "end_of_stream" });
      await saving;
    });
    expect(result.current.state.phase).toBe("ended");
  });

  it("reconnects when a WebSocket opens but never reports ASR ready", async () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useBrowserMicrophone({
      asrReadyTimeoutMs: 100,
      socketOpenTimeoutMs: 100,
    }));
    const firstSocket = await startAndOpen(() => result.current.start("rec_asr_ready_timeout"));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(101);
    });
    expect(firstSocket.close).toHaveBeenCalledWith(4001, "asr_ready_timeout");
    expect(result.current.state.phase).toBe("reconnecting");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    const resumedSocket = FakeWebSocket.latest!;
    expect(resumedSocket).not.toBe(firstSocket);
    expect(resumedSocket.url).toContain("capture_epoch=2");
    expect(resumedSocket.readyState).toBe(FakeWebSocket.CONNECTING);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(101);
    });
    expect(resumedSocket.close).toHaveBeenCalledWith(4002, "reconnect_open_timeout");
    expect(result.current.state.phase).toBe("reconnecting");
  });

  it("flushes the pending tail on pause and ends with END without a second pause flush", async () => {
    const { result } = renderHook(() => useBrowserMicrophone({ endTimeoutMs: 500 }));
    const socket = await startAndOpen(() => result.current.start("rec_stop"));

    act(() => {
      FakeAudioContext.latest!.processor.emit(new Float32Array(800).fill(0.2));
      result.current.togglePause();
    });
    expect(result.current.state.phase).toBe("paused");
    expect(socket.send.mock.calls.map(([payload]) => payload)).toEqual([
      expect.any(ArrayBuffer),
      "FLUSH",
    ]);
    act(() => result.current.togglePause());
    expect(result.current.state.phase).toBe("recording");

    let ending!: Promise<void>;
    act(() => {
      ending = result.current.end();
    });
    await waitFor(() => expect(socket.send).toHaveBeenCalledWith("END"));
    act(() => socket.message({ event_type: "end_of_stream" }));
    await act(async () => ending);

    expect(socket.send.mock.calls.filter(([payload]) => payload === "FLUSH")).toHaveLength(1);
    expect(stream.track.stop).toHaveBeenCalled();
    expect(FakeAudioContext.latest!.close).toHaveBeenCalled();
    expect(result.current.state.phase).toBe("ended");
  });

  it("keeps microphone capture alive and reconnects the same meeting after a socket interruption", async () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useBrowserMicrophone({ socketOpenTimeoutMs: 100 }));
    const firstSocket = await startAndOpen(() => result.current.start("rec_resume"));
    act(() => vi.advanceTimersByTime(101));
    expect(result.current.state.phase).toBe("starting");
    act(() => firstSocket.close());

    expect(result.current.state.phase).toBe("reconnecting");
    expect(result.current.state.statusMessage).toContain("自动恢复");
    expect(stream.track.stop).not.toHaveBeenCalled();

    act(() => vi.advanceTimersByTime(500));
    const resumedSocket = FakeWebSocket.latest!;
    expect(resumedSocket).not.toBe(firstSocket);
    expect(firstSocket.url).toContain("capture_epoch=1");
    expect(resumedSocket.url).toContain("capture_epoch=2");
    act(() => {
      resumedSocket.open();
      resumedSocket.message({ event_type: "asr_ready", ready: true });
    });
    expect(result.current.state.phase).toBe("recording");
    expect(result.current.state.error).toBeNull();
  });

  it("continues after a cancelled reload and releases only on actual pagehide", async () => {
    const { result } = renderHook(() => useBrowserMicrophone());
    const socket = await startAndOpen(() => result.current.start("rec_stay"));
    act(() => socket.message({ event_type: "asr_ready", ready: true }));
    window.addEventListener("beforeunload", (event) => event.preventDefault(), { once: true });
    act(() => { window.dispatchEvent(new Event("beforeunload", { cancelable: true })); });
    expect(stream.track.stop).not.toHaveBeenCalled();
    act(() => FakeAudioContext.latest!.processor.emit(new Float32Array(9_600).fill(0.2)));
    expect(socket.send).toHaveBeenCalledWith(expect.any(ArrayBuffer));
    act(() => { window.dispatchEvent(new Event("pagehide")); });
    expect(stream.track.stop).toHaveBeenCalledTimes(1);
    expect(socket.close).toHaveBeenCalled();
    expect(result.current.state.phase).toBe("error");
  });

  it("records only shared audio without requesting a mic and drains the final PCM on share loss", async () => {
    const { result } = renderHook(() => useBrowserMicrophone());
    const display = new FakeMediaStream();
    const webCapture = { take: () => ({ microphone: null, display: display as unknown as MediaStream }) };
    const socket = await startAndOpen(() => result.current.start("rec_desktop", { webCapture }));
    expect(result.current.state.webAudioMode).toBe("meeting_audio");
    expect(result.current.state.statusMessage).not.toContain("麦克风");
    const context = FakeAudioContext.latest!;
    expect(context.createMediaStreamSource).toHaveBeenCalledExactlyOnceWith(display);
    act(() => {
      socket.message({ event_type: "asr_ready", ready: true });
      context.processor.emit(new Float32Array(2000).fill(0.12));
    });
    expect(result.current.state.inputLevel).toBeGreaterThan(0);
    act(() => { display.track.dispatchEvent(new Event("ended")); });
    expect(socket.send.mock.calls.map(([frame]) => frame instanceof ArrayBuffer ? frame.byteLength : frame))
      .toEqual([1600 * 4, 400 * 4, "END"]);
    await act(async () => socket.message({
      event_type: "end_of_stream", recording_saved: true, audio_status: "saved",
      received_samples: 2000, persisted_samples: 2000,
    }));
    expect(result.current.state).toMatchObject({
      phase: "error", captureInterrupted: true, recordingWarning: null, confirmedDurationMs: 125,
    });
    expect(result.current.state.error).toContain("重新共享电脑声音");
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    expect(display.track.stop).toHaveBeenCalledOnce();
    expect(context.close).toHaveBeenCalledOnce();
  });

  it("closes a computer-only grant on startup failure without retrying or blaming microphone permissions", async () => {
    const { result } = renderHook(() => useBrowserMicrophone());
    const display = new FakeMediaStream();
    const webCapture = { take: () => ({ microphone: null, display: display as unknown as MediaStream }) };
    FakeAudioContext.resumeImplementation = () => Promise.reject(new DOMException("denied", "NotAllowedError"));
    await act(async () => {
      await expect(result.current.start("rec_resume_error", { webCapture })).rejects.toThrow("denied");
    });
    expect(result.current.state.error).toContain("共享声音启动失败");
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    expect(display.track.stop).toHaveBeenCalledOnce();
    expect(FakeAudioContext.latest!.close).toHaveBeenCalledOnce();
    expect(FakeWebSocket.latest).toBeNull();
  });

  it("keeps computer-only mode across a websocket reconnect without ever asking for the mic", async () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useBrowserMicrophone());
    const display = new FakeMediaStream();
    const webCapture = { take: () => ({ microphone: null, display: display as unknown as MediaStream }) };
    const first = await startAndOpen(() => result.current.start("rec_reconnect", { webCapture }));
    act(() => first.close());
    act(() => vi.advanceTimersByTime(500));
    const next = FakeWebSocket.latest!;
    expect(next).not.toBe(first);
    act(() => {
      next.open();
      next.message({ event_type: "asr_ready", ready: true });
      FakeAudioContext.latest!.processor.emit(new Float32Array(1600).fill(0.15));
    });
    expect(next.send).toHaveBeenCalledWith(expect.any(ArrayBuffer));
    expect(result.current.state).toMatchObject({ phase: "recording", webAudioMode: "meeting_audio" });
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    expect(display.track.stop).not.toHaveBeenCalled();
  });

  it("sends overlapping browser voices to their own sessions without doubling the timeline", async () => {
    const { result } = renderHook(() => useMeetingMicrophone({}));
    const display = new FakeMediaStream();
    const webCapture = { take: vi.fn(() => ({
      microphone: stream as unknown as MediaStream, display: display as unknown as MediaStream,
    })) };
    let startup!: Promise<void>;
    act(() => { startup = result.current.start("rec_parallel", { webCapture, inputSource: "dual_track" }); });
    const outcome = startup.catch((error: unknown) => error);
    await flushMicrotasks();
    const sockets = FakeWebSocket.instances;
    expect(sockets.map(s => new URL(s.url).searchParams.get("audio_source"))).toEqual(["browser_live_mic", "system_audio"]);
    act(() => sockets.forEach(socket => socket.open()));
    await act(async () => { expect(await outcome).toBeUndefined(); });
    expect(webCapture.take).toHaveBeenCalledOnce();
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    act(() => sockets.forEach((socket, i) => {
      socket.message({ event_type: "asr_ready", ready: true });
      FakeAudioContext.instances[i].processor.emit(new Float32Array(1600).fill(i ? 0.17 : 0.02));
    }));
    expect(result.current.state.webAudioMode).toBe("mic_and_meeting_audio");
    sockets.forEach((socket, i) => {
      const frames = socket.send.mock.calls.filter(([frame]) => frame instanceof ArrayBuffer);
      expect(frames).toHaveLength(1);
      expect(new Float32Array(frames[0][0])[0]).toBeCloseTo(i ? 0.17 : 0.02);
    });
    act(() => result.current.togglePause());
    expect(result.current.state.phase).toBe("paused");
    act(() => result.current.togglePause());
    act(() => { display.track.dispatchEvent(new Event("ended")); });
    expect(stream.track.stop).not.toHaveBeenCalled();
    expect(result.current.state.phase).toBe("recording");
    expect(result.current.state.shareEnded).toBe(true);
    act(() => { sockets[1].message({ event_type: "end_of_stream" }); });
    await flushMicrotasks();
    expect(result.current.state.phase).toBe("recording");
    let stop!: Promise<void>;
    act(() => { stop = result.current.end(); });
    act(() => { sockets[0].message({ event_type: "end_of_stream" }); });
    await act(async () => { await stop; });
    expect(stream.track.stop).toHaveBeenCalledOnce();
    expect(display.track.stop).toHaveBeenCalledOnce();
    for (const socket of sockets) expect(socket.send).toHaveBeenLastCalledWith("END");
  });

  it("keeps quiet local speech intelligible over sustained sharing and restores the desktop between turns", async () => {
    const { result } = renderHook(() => useBrowserMicrophone());
    const display = new FakeMediaStream();
    const webCapture = { take: () => ({
      microphone: stream as unknown as MediaStream, display: display as unknown as MediaStream,
    }) };
    const socket = await startAndOpen(() => result.current.start("rec_two_voices", { webCapture }));
    act(() => socket.message({ event_type: "asr_ready", ready: true }));
    const context = FakeAudioContext.latest!;
    const play = (mic: number, pc: number) => act(() => {
      const local = Float32Array.from({ length: 1600 }, (_, i) => mic * Math.sin(i * Math.PI / 16));
      const shared = Float32Array.from({ length: 1600 }, (_, i) => pc * Math.sin(i * Math.PI / 8));
      context.processor.emit(local, shared);
    });
    const lastFrame = () => new Float32Array(socket.send.mock.calls.filter(([data]) => data instanceof ArrayBuffer).at(-1)![0]);
    const amplitude = (samples: Float32Array, divisor: number) =>
      Math.abs(samples.reduce((sum, value, i) => sum + value * Math.sin(i * Math.PI / divisor), 0)) / 800;
    play(0, 0.18);
    expect(amplitude(lastFrame(), 8)).toBeCloseTo(0.18, 2);
    for (let n = 0; n < 5; n++) play(0.02, 0.18);
    expect(amplitude(lastFrame(), 16)).toBeGreaterThan(0.06);
    expect(amplitude(lastFrame(), 8)).toBeGreaterThan(0.005);
    expect(amplitude(lastFrame(), 16)).toBeGreaterThan(2 * amplitude(lastFrame(), 8));
    for (let n = 0; n < 10; n++) play(0, 0.18);
    expect(amplitude(lastFrame(), 8)).toBeCloseTo(0.18, 2);
    play(1, 1);
    expect(lastFrame().every(v => Math.abs(v) <= 1)).toBe(true);
    expect(socket.send.mock.calls.filter(([data]) => data instanceof ArrayBuffer)).toHaveLength(17);
  });

  it.each(["microphone", "display"])("retains the other input when %s ends, flushes on last loss", async (first) => {
    const { result } = renderHook(() => useBrowserMicrophone());
    const display = new FakeMediaStream();
    const webCapture = { take: () => ({
      microphone: stream as unknown as MediaStream, display: display as unknown as MediaStream,
    }) };
    const socket = await startAndOpen(() => result.current.start("rec_lost", { webCapture }));
    expect(result.current.state.webAudioMode).toBe("mic_and_meeting_audio");
    act(() => socket.message({ event_type: "asr_ready", ready: true }));
    const micFirst = first === "microphone";
    const [lost, live] = micFirst ? [stream, display] : [display, stream];
    act(() => { lost.track.dispatchEvent(new Event("ended")); });
    expect(result.current.state.micEnded).toBe(micFirst);
    expect(result.current.state.shareEnded).toBe(!micFirst);
    expect(result.current.state.webAudioMode).toBe(micFirst ? "meeting_audio" : "microphone");
    expect(result.current.state.phase).toBe("recording");
    expect(live.track.stop).not.toHaveBeenCalled();
    act(() => FakeAudioContext.latest!.processor.emit(new Float32Array(9_600).fill(0.3)));
    expect(socket.send).toHaveBeenCalledWith(expect.any(ArrayBuffer));
    act(() => { live.track.dispatchEvent(new Event("ended")); });
    expect(socket.send).toHaveBeenLastCalledWith("END");
    await act(async () => { socket.message({ event_type: "end_of_stream" }); });
    expect(result.current.state.phase).toBe("error");
    expect(result.current.state.error).toContain("收音已中断");
    expect(display.track.stop).toHaveBeenCalledTimes(1);
    expect(stream.track.stop).toHaveBeenCalledTimes(1);
  });

  it("stops a disconnected microphone-only capture and offers recovery", async () => {
    const { result } = renderHook(() => useBrowserMicrophone());
    const socket = await startAndOpen(() => result.current.start("rec_mic_lost"));
    act(() => socket.message({ event_type: "asr_ready", ready: true }));
    act(() => { stream.track.dispatchEvent(new Event("ended")); });
    expect(socket.send).toHaveBeenLastCalledWith("END");
    await act(async () => { socket.message({ event_type: "end_of_stream" }); });
    expect(result.current.state.phase).toBe("error");
    expect(result.current.state.error).toContain("收音已中断");
  });

  it("stops tracks and the AudioContext when the page unmounts", async () => {
    const { result, unmount } = renderHook(() => useBrowserMicrophone());
    await startAndOpen(() => result.current.start("rec_unmount"));

    unmount();

    expect(stream.track.stop).toHaveBeenCalled();
    expect(FakeAudioContext.latest!.close).toHaveBeenCalled();
  });


  it.each(["disconnect", "timeout", "partial", "no-proof", "send-failed", "bad-samples"])(
    "does not claim a safe recording on %s and keeps confirmed duration",
    async (reason) => {
      vi.useFakeTimers();
      const { result } = renderHook(() => useBrowserMicrophone({ endTimeoutMs: 100 }));
      const socket = await startAndOpen(() => result.current.start("rec_receipt"));
      act(() => {
        socket.message({ event_type: "asr_ready", ready: true, supports_end_samples: true });
        FakeAudioContext.latest!.processor.emit(new Float32Array(32_000).fill(.2));
        socket.message({ event_type: "recording_progress", confirmed_duration_ms: 1000, persisted_samples: 16000 });
        if (reason === "disconnect") socket.close();
        if (reason === "send-failed") socket.send.mockImplementationOnce(() => { throw new Error("send failed"); });
      });
      await act(async () => {
        const saving = result.current.end();
        if (reason === "partial") socket.message({
          event_type: "end_of_stream", audio_status: "partial", recording_saved: false,
          confirmed_duration_ms: 1000, gaps: [{ start_ms: 1000, end_ms: 2000, reason: "stream_interrupted" }],
        });
        if (reason === "bad-samples") socket.message({
          event_type: "end_of_stream", audio_status: "saved", recording_saved: true,
          confirmed_duration_ms: 1000, persisted_samples: 16000, received_samples: 32000,
        });
        if (reason === "no-proof") socket.message({ event_type: "end_of_stream" });
        await vi.advanceTimersByTimeAsync(101);
        await saving;
      });
      expect(result.current.state.statusMessage).not.toContain("安全封存");
      expect(result.current.state.statusMessage).toMatch(/已确认保存.*00:01/);
      expect(result.current.state.statusMessage).toMatch(/可能缺失.*00:01.*00:02/);
      expect(result.current.state.statusMessage).toContain("回放");
      expect(stream.track.stop).toHaveBeenCalled();
    },
  );

  it("sends actual sample count including the tail and accepts only a matching ACK", async () => {
    const { result } = renderHook(() => useBrowserMicrophone());
    const socket = await startAndOpen(() => result.current.start("rec_verified"));
    await act(async () => {
      socket.message({ event_type: "asr_transport_ready", supports_end_samples: true });
      FakeAudioContext.latest!.processor.emit(new Float32Array(8400).fill(.2));
      const saving = result.current.end();
      socket.message({ event_type: "end_of_stream", audio_status: "saved", recording_saved: true,
        confirmed_duration_ms: 525, received_samples: 8400, persisted_samples: 8400, gaps: [] });
      await saving;
    });
    expect(JSON.parse(socket.send.mock.calls.at(-1)?.[0])).toEqual({ command: "END", sent_samples: 8400 });
    expect(result.current.state.statusMessage).toContain("安全封存");
  });

  it("requeues unsent audio, scopes END to the new socket and retains the earlier gap warning", async () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useBrowserMicrophone());
    const first = await startAndOpen(() => result.current.start("rec_send_retry"));
    act(() => {
      FakeAudioContext.latest!.processor.emit(new Float32Array(16_000).fill(.2));
      first.send.mockImplementationOnce(() => { throw new Error("transport down"); });
      FakeAudioContext.latest!.processor.emit(new Float32Array(1600).fill(.1));
    });
    expect(result.current.state.phase).toBe("reconnecting");
    await act(() => vi.advanceTimersByTimeAsync(501));
    const next = FakeWebSocket.latest!;
    await act(async () => {
      next.open();
      next.message({ event_type: "asr_ready", ready: true, supports_end_samples: true });
      const saving = result.current.end();
      next.message({ event_type: "end_of_stream", audio_status: "saved", recording_saved: true,
        confirmed_duration_ms: 100, received_samples: 1600, persisted_samples: 1600, gaps: [] });
      await saving;
    });
    expect(next.send.mock.calls[0][0].byteLength).toBe(6400);
    expect(JSON.parse(next.send.mock.calls.at(-1)?.[0])).toEqual({ command: "END", sent_samples: 1600 });
    expect(result.current.state.statusMessage).not.toContain("安全封存");
    expect(result.current.state.statusMessage).toContain("可能缺失");
  });

  it.each([false, true])("reports overflow separately from transmitted samples, reconnected=%s", async (reconnect) => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useBrowserMicrophone());
    const socket = await startAndOpen(() => result.current.start("rec_overflow"));
    act(() => {
      socket.message({ event_type: "asr_ready", ready: true, supports_end_samples: true });
      FakeAudioContext.latest!.processor.emit(new Float32Array(16_000).fill(.1));
      socket.message({ event_type: "recording_progress", confirmed_duration_ms: 1000, persisted_samples: 16_000 });
      if (reconnect) socket.close();
      else socket.bufferedAmount = 3 * 1024 * 1024;
      FakeAudioContext.latest!.processor.emit(new Float32Array(455 * 1600).fill(.2));
    });
    expect(result.current.state.droppedFrames).toBe(5);
    if (reconnect) await act(() => vi.advanceTimersByTimeAsync(501));
    const current = FakeWebSocket.latest!;
    const offset = reconnect ? 0 : 1000;
    const samples = (45000 + offset) * 16;
    const gap = { start_ms: offset, end_ms: offset + 500, reason: "browser_queue_overflow" };
    await act(async () => {
      if (reconnect) {
        current.open();
        current.message({ event_type: "asr_ready", ready: true, supports_end_samples: true });
      }
      const saving = result.current.end();
      current.message({ event_type: "end_of_stream", audio_status: "partial", recording_saved: false,
        received_samples: samples, persisted_samples: samples, gaps: [gap] });
      await saving;
    });
    expect(JSON.parse(current.send.mock.calls.at(-1)?.[0])).toEqual({
      command: "END", sent_samples: samples, client_gaps: [gap],
    });
    expect(result.current.state.confirmedDurationMs).toBe(46000);
    expect(result.current.state.statusMessage).toContain("可能缺失区间：00:01–00:01.500。");
  });
});
