import { useCallback, useEffect, useRef, useState } from "react";
import type { ActivePartial, MeetingInputSource } from "../../domain/events";
import type { NativeCaptureHealth } from "../../desktop/nativeCaptureHealth";
import { resolveLocalWebSocketUrl } from "../../api/localApiBase";
import { connectWebAudio, stopStream, type WebAudioMode } from "./webAudioMixer";
import type { WebAudioLevels } from "./webAudioGraph";
import { requestMicrophone, type WebCapture } from "./webCapture";
import { RecordingReceipt } from "./recordingReceipt";
import { pcmLevel, StreamingPcmFramer } from "./audioPcm";

export type MicrophonePhase =
  | "idle"
  | "requesting"
  | "connecting"
  | "reconnecting"
  | "starting"
  | "recording"
  | "paused"
  | "stopping"
  | "ended"
  | "error";

export interface BrowserMicrophoneState {
  phase: MicrophonePhase;
  webAudioMode?: WebAudioMode;
  sourceLevels?: WebAudioLevels;
  shareEnded?: boolean;
  micEnded?: boolean;
  captureInterrupted?: boolean;
  asrReady: boolean;
  recordingOnly?: boolean;
  captureMeetingId?: string;
  recordingWarning?: string | null;
  confirmedDurationMs?: number | null;
  bufferingAudio?: boolean;
  inputLevel: number;
  inputLevelAvailable?: boolean;
  elapsedMs: number | null;
  activePartial: ActivePartial | null;
  error: string | null;
  statusMessage: string;
  droppedFrames: number;
  systemAudioHealth?: NativeCaptureHealth | null;
}

export function lostAllInputs({ webAudioMode, micEnded, shareEnded }: BrowserMicrophoneState) {
  if (webAudioMode === "meeting_audio") return shareEnded;
  if (webAudioMode === "mic_and_meeting_audio") return micEnded && shareEnded;
  return micEnded;
}

interface UseBrowserMicrophoneOptions {
  asrBaseUrl?: string;
  permissionTimeoutMs?: number;
  audioContextTimeoutMs?: number;
  audioWorkletLoadTimeoutMs?: number;
  socketOpenTimeoutMs?: number;
  asrReadyTimeoutMs?: number;
  endTimeoutMs?: number;
}

export interface BrowserMicrophoneController {
  state: BrowserMicrophoneState;
  inputSource?: MeetingInputSource;
  supportsPause?: boolean;
  start(meetingId: string, options?: MeetingCaptureStartOptions): Promise<void>;
  togglePause(): void;
  end(): Promise<void>;
  acknowledgeCommitted(segmentIds: Iterable<string>): void;
}

export interface MeetingCaptureStartOptions {
  webCapture?: WebCapture;
  grantedInput?: { kind: "microphone" | "system_audio"; stream: MediaStream };
  inputDeviceId?: string | null;
  inputSource?: MeetingInputSource;
}

interface MicrophoneRuntime {
  meetingId: string;
  stream: MediaStream | null;
  context: AudioContext | null;
  display: MediaStream | null;
  mixer: ReturnType<typeof connectWebAudio> | null;
  processor: AudioNode | null;
  monitor: GainNode | null;
  socket: WebSocket | null;
  framer: StreamingPcmFramer | null;
  receipt: RecordingReceipt;
  paused: boolean;
  stopping: boolean;
  disposed: boolean;
  startedAtMs: number;
  pausedAtMs: number | null;
  totalPausedMs: number;
  stoppedAtMs: number | null;
  lastLevelAtMs: number;
  terminalPromise: Promise<void>;
  resolveTerminal: () => void;
  openPromise: Promise<void>;
  resolveOpen: () => void;
  reconnectAttempts: number;
  captureEpoch: number;
  reconnectTimer: number | null;
  stableConnectionTimer: number | null;
  initialSocketOpenTimer: number | null;
  cancelInitialSocketOpen: (() => void) | null;
  socketOpenTimer: number | null;
  asrReadyTimer: number | null;
  flushPending: boolean;
}

const SESSION_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
const DEFAULT_PERMISSION_TIMEOUT_MS = 15_000;
const DEFAULT_AUDIO_CONTEXT_TIMEOUT_MS = 1_500;
const DEFAULT_AUDIO_WORKLET_LOAD_TIMEOUT_MS = 1_500;
const DEFAULT_SOCKET_OPEN_TIMEOUT_MS = 5_000;
// Keep the browser deadline just above the backend recognizer's 60 s warm-up
// contract. Warm resident workers normally answer in under a second, while a
// cold model must be allowed to finish instead of being restarted in a loop.
const DEFAULT_ASR_READY_TIMEOUT_MS = 65_000;
const DEFAULT_END_TIMEOUT_MS = 12_000;
const MAX_RECONNECT_ATTEMPTS = 3;
const STABLE_CONNECTION_RESET_MS = 30_000;
const STREAM_FLUSH_COMMAND = "FLUSH";

const initialState: BrowserMicrophoneState = {
  phase: "idle",
  webAudioMode: "microphone",
  sourceLevels: undefined,
  shareEnded: false,
  micEnded: false,
  captureInterrupted: false,
  asrReady: false,
  recordingOnly: false,
  recordingWarning: null,
  confirmedDurationMs: null,
  bufferingAudio: false,
  inputLevel: 0,
  inputLevelAvailable: true,
  elapsedMs: null,
  activePartial: null,
  error: null,
  statusMessage: "尚未开始录音",
  droppedFrames: 0,
};

function deferred(): { promise: Promise<void>; resolve: () => void } {
  let resolve: () => void = () => {};
  const promise = new Promise<void>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function errorMessage(error: unknown, sharing: boolean): string {
  if (sharing) return error instanceof Error && !(error instanceof DOMException)
    ? error.message : "共享声音启动失败，请重新选择声音来源。";
  if (error instanceof DOMException && error.name === "NotAllowedError") {
    return "麦克风权限被拒绝，请在浏览器和系统设置中允许访问";
  }
  if (error instanceof DOMException && error.name === "NotFoundError") {
    return "没有找到可用的麦克风";
  }
  if (error instanceof Error) return error.message;
  return "麦克风启动失败";
}

function buildWebSocketUrl(meetingId: string, captureEpoch: number, baseUrl = "", systemAudio = false): string {
  const url = new URL(resolveLocalWebSocketUrl(
    `/live/asr/stream/ws/${encodeURIComponent(meetingId)}`,
    baseUrl,
  ));
  url.search = new URLSearchParams({
    audio_source: systemAudio ? "system_audio" : "browser_live_mic",
    capture_epoch: String(captureEpoch),
    transport_handshake: "1",
  }).toString();
  return url.toString();
}

/**
 * An embedded browser can leave resume() pending when autoplay or device
 * permission is waiting on another surface. Keep startup bounded and consume
 * a late rejection so it cannot become an unhandled promise.
 */
function resumeAudioContext(context: AudioContext, timeoutMs: number, sharing: boolean): Promise<void> {
  return new Promise((resolve, reject) => {
    let settled = false;
    const timer = window.setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error(sharing ? "共享声音启动超时，请重新选择声音来源。" : "麦克风音频上下文启动超时，请检查浏览器页面权限后重试"));
    }, timeoutMs);
    let request: Promise<void>;
    try {
      request = context.resume();
    } catch (error) {
      settled = true;
      window.clearTimeout(timer);
      reject(error);
      return;
    }
    Promise.resolve(request).then(
      () => {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        resolve();
      },
      (error) => {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        reject(error);
      },
    );
  });
}

/**
 * WebKit can leave addModule() pending even after its AudioContext resumed.
 * Treat a slow worklet as unavailable and use ScriptProcessor for this session.
 */
function loadAudioWorkletModule(
  context: AudioContext,
  moduleUrl: string,
  timeoutMs: number,
): Promise<boolean> {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (loaded: boolean) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      resolve(loaded);
    };
    const timer = window.setTimeout(() => finish(false), timeoutMs);
    let request: Promise<void>;
    try {
      request = context.audioWorklet.addModule(moduleUrl);
    } catch {
      finish(false);
      return;
    }
    Promise.resolve(request).then(
      () => finish(true),
      () => finish(false),
    );
  });
}

function elapsed(runtime: MicrophoneRuntime, nowMs = Date.now()): number {
  const end = runtime.stoppedAtMs ?? runtime.pausedAtMs ?? nowMs;
  return Math.max(0, end - runtime.startedAtMs - runtime.totalPausedMs);
}

export function useBrowserMicrophone(
  options: UseBrowserMicrophoneOptions = {},
): BrowserMicrophoneController {
  const [state, setState] = useState<BrowserMicrophoneState>(initialState);
  const runtimeRef = useRef<MicrophoneRuntime | null>(null);
  const optionsRef = useRef(options);
  optionsRef.current = options;

  const updateState = useCallback((patch: Partial<BrowserMicrophoneState>) => {
    setState((current) => ({ ...current, ...patch }));
  }, []);

  const closeAudio = useCallback((runtime: MicrophoneRuntime) => {
    try { runtime.processor?.disconnect(); } catch { /* already detached */ }
    try { runtime.monitor?.disconnect(); } catch { /* already detached */ }
    if (runtime.mixer) runtime.mixer.dispose();
    else {
      stopStream(runtime.stream);
      stopStream(runtime.display);
    }
    runtime.processor = null;
    runtime.monitor = null;
    runtime.mixer = null;
    runtime.display = null;
    runtime.stream = null;
    if (runtime.context) void runtime.context.close().catch(() => undefined);
    runtime.context = null;
  }, []);

  const dispose = useCallback((runtime: MicrophoneRuntime, closeSocket = true) => {
    if (runtime.disposed) return;
    runtime.disposed = true;
    runtime.cancelInitialSocketOpen?.();
    if (runtime.reconnectTimer !== null) window.clearTimeout(runtime.reconnectTimer);
    if (runtime.stableConnectionTimer !== null) window.clearTimeout(runtime.stableConnectionTimer);
    if (runtime.socketOpenTimer !== null) window.clearTimeout(runtime.socketOpenTimer);
    if (runtime.asrReadyTimer !== null) window.clearTimeout(runtime.asrReadyTimer);
    runtime.reconnectTimer = null;
    runtime.stableConnectionTimer = null;
    runtime.socketOpenTimer = null;
    runtime.asrReadyTimer = null;
    closeAudio(runtime);
    if (closeSocket && runtime.socket && runtime.socket.readyState < WebSocket.CLOSING) {
      try { runtime.socket.close(1000, "client_cleanup"); } catch { /* already closed */ }
    }
    runtime.resolveOpen();
    runtime.resolveTerminal();
  }, [closeAudio]);

  const flushQueue = useCallback((runtime: MicrophoneRuntime, force = false) => {
    const socket = runtime.socket;
    if (!socket || socket.readyState !== WebSocket.OPEN) return false;
    try {
      runtime.receipt.flush(socket, force);
      if (runtime.flushPending) {
        socket.send(STREAM_FLUSH_COMMAND);
        runtime.flushPending = false;
      }
      return true;
    } catch {
      runtime.receipt.disconnected("录音发送失败");
      updateState({ recordingWarning: runtime.receipt.warning });
      try { socket.close(4003, "send_failed"); } catch { /* preserve queued audio */ }
      return false;
    }
  }, [updateState]);

  const queueOrSend = useCallback((runtime: MicrophoneRuntime, frame: Float32Array) => {
    const receipt = runtime.receipt;
    const dropped = receipt.droppedFrames;
    receipt.enqueue(frame);
    if (dropped !== receipt.droppedFrames) {
      updateState({
        droppedFrames: receipt.droppedFrames,
        recordingWarning: receipt.warning,
        statusMessage: "连接中断时间过长，部分最早音频未能发送",
      });
    }
    flushQueue(runtime);
  }, [flushQueue, updateState]);

  const consumeAudio = useCallback((runtime: MicrophoneRuntime, samples: Float32Array) => {
    if (runtime.disposed || runtime.paused || runtime.stopping || !runtime.framer) return;
    const nowMs = Date.now();
    if (nowMs - runtime.lastLevelAtMs >= 100) {
      runtime.lastLevelAtMs = nowMs;
      updateState({
        inputLevel: pcmLevel(samples),
        sourceLevels: runtime.mixer?.levels(),
        elapsedMs: elapsed(runtime, nowMs),
      });
    }
    for (const frame of runtime.framer.push(samples)) queueOrSend(runtime, frame);
  }, [queueOrSend, updateState]);

  const start = useCallback(async (
    meetingId: string,
    startOptions: MeetingCaptureStartOptions = {},
  ) => {
    const normalizedMeetingId = meetingId.trim();
    if (!SESSION_ID_PATTERN.test(normalizedMeetingId)) throw new Error("会议 ID 格式无效");
    const asrBaseUrl = optionsRef.current.asrBaseUrl;
    const granted = startOptions.grantedInput;
    const systemAudio = granted?.kind === "system_audio";
    buildWebSocketUrl(normalizedMeetingId, 1, asrBaseUrl, systemAudio);
    if (runtimeRef.current && !runtimeRef.current.disposed) dispose(runtimeRef.current);

    updateState({
      ...initialState,
      phase: "requesting",
      captureMeetingId: normalizedMeetingId,
      statusMessage: startOptions.webCapture || granted ? "正在连接共享声音" : "正在请求麦克风权限",
    });

    const terminal = deferred();
    const opened = deferred();
    const runtime: MicrophoneRuntime = {
      meetingId: normalizedMeetingId,
      stream: null,
      context: null,
      display: null,
      mixer: null,
      processor: null,
      monitor: null,
      socket: null,
      framer: null,
      receipt: new RecordingReceipt(),
      paused: false,
      stopping: false,
      disposed: false,
      startedAtMs: Date.now(),
      pausedAtMs: null,
      totalPausedMs: 0,
      stoppedAtMs: null,
      lastLevelAtMs: 0,
      terminalPromise: terminal.promise,
      resolveTerminal: terminal.resolve,
      openPromise: opened.promise,
      resolveOpen: opened.resolve,
      reconnectAttempts: 0,
      captureEpoch: 1,
      reconnectTimer: null,
      stableConnectionTimer: null,
      initialSocketOpenTimer: null,
      cancelInitialSocketOpen: null,
      socketOpenTimer: null,
      asrReadyTimer: null,
      flushPending: false,
    };
    runtimeRef.current = runtime;

    try {
      const pair = startOptions.webCapture?.take();
      runtime.display = systemAudio ? granted.stream : pair?.display ?? null;
      // An explicit null is a computer-only grant. Never request a microphone as a fallback.
      runtime.stream = granted ? (systemAudio ? null : granted.stream) : pair ? pair.microphone : await requestMicrophone(
        optionsRef.current.permissionTimeoutMs ?? DEFAULT_PERMISSION_TIMEOUT_MS,
        startOptions.inputDeviceId?.trim() || null,
      );
      if (runtimeRef.current !== runtime || runtime.disposed) {
        closeAudio(runtime);
        return;
      }
      updateState({
        phase: "starting",
        webAudioMode: runtime.display ? runtime.stream ? "mic_and_meeting_audio" : "meeting_audio" : "microphone",
        statusMessage: pair || granted ? "已取得共享权限，正在初始化音频采集" : "麦克风权限已通过，正在初始化音频采集",
      });

      const AudioContextConstructor = window.AudioContext;
      if (!AudioContextConstructor) throw new Error("当前浏览器不支持 AudioContext");
      runtime.context = new AudioContextConstructor({
        latencyHint: "interactive",
        sampleRate: 16_000,
      });
      await resumeAudioContext(
        runtime.context,
        optionsRef.current.audioContextTimeoutMs ?? DEFAULT_AUDIO_CONTEXT_TIMEOUT_MS,
        Boolean(pair || granted),
      );
      if (runtimeRef.current !== runtime || runtime.disposed || runtime.stopping) return;
      runtime.framer = new StreamingPcmFramer(runtime.context.sampleRate);
      const reportLoss = (source: "micEnded" | "shareEnded") => {
        if (runtimeRef.current !== runtime || runtime.disposed || runtime.stopping) return;
        const other = source === "micEnded" ? "meeting_audio" : "microphone";
        setState((current) => ({
          ...current, [source]: true, sourceLevels: undefined,
          webAudioMode: current.webAudioMode === "mic_and_meeting_audio" ? other : current.webAudioMode,
        }));
      };
      // The graph owns both streams from here, even if construction fails.
      const { stream, display } = runtime;
      runtime.stream = runtime.display = null;
      runtime.mixer = connectWebAudio(
        runtime.context, stream, display,
        () => reportLoss("shareEnded"),
        () => reportLoss("micEnded"),
      );
      runtime.monitor = runtime.context.createGain();
      runtime.monitor.gain.value = 0;

      const mixer = runtime.mixer;
      const channels = mixer.channels;
      let processor: AudioNode | null = null;
      if (runtime.context.audioWorklet && typeof AudioWorkletNode !== "undefined") {
        try {
          const loaded = await loadAudioWorkletModule(
            runtime.context,
            new URL("./audio-capture-worklet.js", import.meta.url).href,
            optionsRef.current.audioWorkletLoadTimeoutMs
              ?? DEFAULT_AUDIO_WORKLET_LOAD_TIMEOUT_MS,
          );
          if (runtimeRef.current !== runtime || runtime.disposed) return;
          if (loaded) {
            const worklet = new AudioWorkletNode(runtime.context, "meeting-copilot-audio-capture", {
              numberOfInputs: 1,
              channelCount: channels,
              channelCountMode: "explicit",
              numberOfOutputs: 1,
              outputChannelCount: [1],
            });
            worklet.port.onmessage = ({ data }: MessageEvent<Float32Array | [Float32Array, Float32Array]>) => {
              consumeAudio(runtime, Array.isArray(data) ? mixer.mix(data[0], data[1]) : data);
            };
            processor = worklet;
          }
        } catch {
          processor = null;
        }
      }
      if (!processor) {
        const scriptProcessor = runtime.context.createScriptProcessor(4_096, channels, 1);
        scriptProcessor.onaudioprocess = (event) => {
          const input = event.inputBuffer;
          const shared = channels === 2 && input.numberOfChannels > 1 ? input.getChannelData(1) : undefined;
          consumeAudio(runtime, mixer.mix(input.getChannelData(0), shared));
        };
        processor = scriptProcessor;
      }
      runtime.processor = processor;
      runtime.mixer.output.connect(processor);
      processor.connect(runtime.monitor);
      runtime.monitor.connect(runtime.context.destination);

      const connectSocket = (initialHandshake?: {
        onOpen(): void;
        onClose(): void;
      }): void => {
        if (runtime.disposed || runtime.stopping) return;
        const socket = new WebSocket(buildWebSocketUrl(
          normalizedMeetingId,
          runtime.captureEpoch,
          asrBaseUrl,
          systemAudio,
        ));
        runtime.socket = socket;
        runtime.receipt.beginConnection();
        socket.binaryType = "arraybuffer";
        let preparationResolved = false;
        socket.onopen = () => {
          if (runtime.disposed || runtime.socket !== socket) return;
          if (runtime.socketOpenTimer !== null) {
            window.clearTimeout(runtime.socketOpenTimer);
            runtime.socketOpenTimer = null;
          }
          initialHandshake?.onOpen();
          runtime.resolveOpen();
          if (!flushQueue(runtime, runtime.flushPending)) return;
          if (runtime.stableConnectionTimer !== null) window.clearTimeout(runtime.stableConnectionTimer);
          runtime.stableConnectionTimer = window.setTimeout(() => {
            runtime.reconnectAttempts = 0;
            runtime.stableConnectionTimer = null;
          }, STABLE_CONNECTION_RESET_MS);
          if (runtime.asrReadyTimer !== null) window.clearTimeout(runtime.asrReadyTimer);
          runtime.asrReadyTimer = window.setTimeout(() => {
            if (runtime.disposed || runtime.stopping || runtime.socket !== socket || preparationResolved) return;
            runtime.asrReadyTimer = null;
            updateState({
              phase: "reconnecting",
              asrReady: false,
              error: null,
              statusMessage: "实时识别服务未就绪，正在自动恢复",
            });
            try {
              if (socket.readyState < WebSocket.CLOSING) socket.close(4001, "asr_ready_timeout");
            } catch {
              // The close handler owns retry scheduling; an already-closed
              // socket will reach it without another action here.
            }
          }, optionsRef.current.asrReadyTimeoutMs ?? DEFAULT_ASR_READY_TIMEOUT_MS);
          updateState({
            phase: runtime.paused ? "paused" : "starting",
            error: null,
            recordingOnly: false,
            bufferingAudio: false,
            statusMessage: runtime.reconnectAttempts ? "录音已恢复，正在续接实时识别" : "收音已连接，正在准备实时识别",
          });
        };
        socket.onmessage = (message) => {
        if (runtime.disposed || runtime.socket !== socket || typeof message.data !== "string") return;
        let event: Record<string, unknown>;
        try {
          event = JSON.parse(message.data) as Record<string, unknown>;
        } catch {
          return;
        }
        if (!event || typeof event !== "object") return;
        const eventType = String(event.event_type ?? "");
        runtime.receipt.observe(event);
        if (eventType === "recording_progress" || eventType === "end_of_stream") {
          updateState({
            recordingWarning: runtime.receipt.warning,
            confirmedDurationMs: runtime.receipt.confirmedDurationMs,
          });
          if (eventType === "end_of_stream") {
            if (runtime.stopping) runtime.resolveTerminal();
            else socket.close(4004, "early_stream_end");
          }
          return;
        }
        if (runtime.stopping) return;
        if (eventType === "asr_transport_ready") {
          // A server can accept the socket before the browser dispatches its
          // `open` callback. Treat the explicit application handshake as an
          // equivalent startup confirmation so a recognizer startup failure
          // remains recoverable instead of rolling back the meeting.
          initialHandshake?.onOpen();
          updateState({
            phase: runtime.paused ? "paused" : "starting",
            error: null,
            statusMessage: "收音已连接，正在准备实时识别",
          });
          return;
        }
        if (eventType === "asr_starting") {
          initialHandshake?.onOpen();
          // The server has accepted the recording stream while the recognizer loads.
          updateState({
            asrReady: false, bufferingAudio: true,
            phase: runtime.paused ? "paused" : "recording",
            statusMessage: "录音中，正在加载语音引擎",
          });
          return;
        }
        if (eventType === "asr_ready" || eventType === "asr_recording_only") {
          const recordingOnly = eventType === "asr_recording_only";
          const ready = !recordingOnly && event.ready === true;
          if (ready || recordingOnly) {
            preparationResolved = true;
            if (runtime.asrReadyTimer !== null) {
              window.clearTimeout(runtime.asrReadyTimer);
              runtime.asrReadyTimer = null;
            }
          }
          updateState({
            asrReady: ready,
            recordingOnly,
            bufferingAudio: false,
            phase: runtime.paused ? "paused" : ready || recordingOnly ? "recording" : "starting",
            statusMessage: recordingOnly ? "录音中，转写待补" : ready ? "实时识别已就绪" : "实时识别仍在准备",
          });
          return;
        }
        if (eventType === "partial" || eventType === "final") {
          const text = String(event.normalized_text ?? event.text ?? "").trim();
          const segmentId = String(event.segment_id ?? "").trim();
          if (text && segmentId) {
            updateState({
              activePartial: {
                segmentId,
                text,
                startedAtMs: typeof event.start_ms === "number" ? event.start_ms : null,
                updatedAtMs: Date.now(),
              },
              statusMessage: eventType === "final" ? "文字已确认，正在整理" : "正在实时识别",
            });
          }
          return;
        }
        if (eventType === "error" || eventType === "provider_error") {
          initialHandshake?.onOpen();
          const messageText = String(event.message ?? event.detail ?? "实时识别服务异常");
          updateState({ phase: "error", error: messageText, statusMessage: messageText });
        }
        };
        socket.onerror = () => {
          if (!runtime.stopping && !runtime.disposed && runtime.socket === socket) {
            updateState({ statusMessage: "录音连接异常，正在尝试恢复" });
          }
        };
        socket.onclose = () => {
          if (runtime.socketOpenTimer !== null) {
            window.clearTimeout(runtime.socketOpenTimer);
            runtime.socketOpenTimer = null;
          }
          if (runtime.asrReadyTimer !== null) {
            window.clearTimeout(runtime.asrReadyTimer);
            runtime.asrReadyTimer = null;
          }
          initialHandshake?.onClose();
          runtime.resolveOpen();
          if (runtime.disposed || runtime.socket !== socket) return;
          if (runtime.stopping) {
            runtime.resolveTerminal();
            return;
          }
          runtime.receipt.disconnected("录音连接中断");
          updateState({ recordingWarning: runtime.receipt.warning });
          if (runtime.stableConnectionTimer !== null) {
            window.clearTimeout(runtime.stableConnectionTimer);
            runtime.stableConnectionTimer = null;
          }
          runtime.reconnectAttempts += 1;
          if (runtime.reconnectAttempts <= MAX_RECONNECT_ATTEMPTS) {
            runtime.captureEpoch += 1;
            const delayMs = Math.min(4_000, 500 * (2 ** (runtime.reconnectAttempts - 1)));
            updateState({
              phase: "reconnecting",
              asrReady: false,
              error: null,
              statusMessage: `连接已中断，正在自动恢复（${runtime.reconnectAttempts}/${MAX_RECONNECT_ATTEMPTS}）`,
            });
            runtime.reconnectTimer = window.setTimeout(() => {
              runtime.reconnectTimer = null;
              connectSocket();
            }, delayMs);
            return;
          }
          runtime.resolveTerminal();
          closeAudio(runtime);
          updateState({
            phase: "error",
            asrReady: false,
            inputLevel: 0,
            error: "自动恢复未成功，请检查连接后继续本场会议",
            statusMessage: "录音连接等待手动继续",
          });
        };
        if (!initialHandshake) {
          runtime.socketOpenTimer = window.setTimeout(() => {
            if (runtime.disposed || runtime.stopping || runtime.socket !== socket) return;
            runtime.socketOpenTimer = null;
            try {
              if (socket.readyState < WebSocket.CLOSING) socket.close(4002, "reconnect_open_timeout");
            } catch {
              // The close handler owns retry scheduling.
            }
          }, optionsRef.current.socketOpenTimeoutMs ?? DEFAULT_SOCKET_OPEN_TIMEOUT_MS);
        }
      };

      updateState({ phase: "connecting", elapsedMs: 0, statusMessage: "正在连接录音服务" });
      await new Promise<void>((resolve, reject) => {
        let settled = false;
        const finish = (handler: () => void) => {
          if (settled) return;
          settled = true;
          if (runtime.initialSocketOpenTimer !== null) {
            window.clearTimeout(runtime.initialSocketOpenTimer);
            runtime.initialSocketOpenTimer = null;
          }
          runtime.cancelInitialSocketOpen = null;
          handler();
        };
        runtime.cancelInitialSocketOpen = () => {
          finish(() => reject(new Error("实时识别服务连接已取消")));
        };
        runtime.initialSocketOpenTimer = window.setTimeout(() => {
          finish(() => reject(new Error("实时识别服务连接超时，请确认本机服务可用后重试")));
        }, optionsRef.current.socketOpenTimeoutMs ?? DEFAULT_SOCKET_OPEN_TIMEOUT_MS);
        try {
          connectSocket({
            onOpen: () => finish(resolve),
            onClose: () => finish(() => reject(new Error("实时识别服务在连接就绪前中断，请重试"))),
          });
        } catch (error) {
          finish(() => reject(error));
        }
      });
    } catch (error) {
      const ownsRuntime = runtimeRef.current === runtime;
      dispose(runtime);
      if (ownsRuntime) runtimeRef.current = null;
      const message = errorMessage(error, Boolean(startOptions.webCapture || granted));
      if (ownsRuntime) {
        updateState({ phase: "error", error: message, statusMessage: message, inputLevel: 0 });
      }
      throw error;
    }
  }, [closeAudio, consumeAudio, dispose, flushQueue, updateState]);

  const togglePause = useCallback(() => {
    const runtime = runtimeRef.current;
    if (!runtime || runtime.disposed || runtime.stopping) return;
    const nowMs = Date.now();
    if (runtime.paused) {
      if (runtime.pausedAtMs !== null) runtime.totalPausedMs += nowMs - runtime.pausedAtMs;
      runtime.pausedAtMs = null;
      runtime.paused = false;
      updateState({ phase: runtime.socket?.readyState === WebSocket.OPEN ? "recording" : "connecting", statusMessage: "已继续录音" });
      return;
    }
    runtime.paused = true;
    runtime.pausedAtMs = nowMs;
    if (runtime.framer) {
      for (const frame of runtime.framer.flush()) queueOrSend(runtime, frame);
    }
    runtime.flushPending = true;
    if (runtime.socket?.readyState === WebSocket.OPEN && !flushQueue(runtime, true)) return;
    updateState({ phase: "paused", inputLevel: 0, elapsedMs: elapsed(runtime, nowMs), statusMessage: "录音已暂停" });
  }, [flushQueue, queueOrSend, updateState]);

  const drainCapture = useCallback(async (interruption?: string) => {
    const runtime = runtimeRef.current;
    if (!runtime || runtime.disposed || runtime.stopping) return;
    runtime.stopping = true;
    runtime.paused = true;
    runtime.stoppedAtMs = Date.now();
    updateState({
      phase: "stopping",
      inputLevel: 0,
      elapsedMs: elapsed(runtime),
      statusMessage: "正在保存录音并整理最终文字",
    });

    if (runtime.framer) {
      for (const frame of runtime.framer.flush()) queueOrSend(runtime, frame);
    }
    closeAudio(runtime);

    if (runtime.socket?.readyState === WebSocket.CONNECTING) {
      await Promise.race([
        runtime.openPromise,
        new Promise<void>((resolve) => window.setTimeout(resolve, 2_000)),
      ]);
    }
    let sendError: string | undefined;
    if (runtime.socket?.readyState === WebSocket.OPEN && flushQueue(runtime, true)) {
      const deadline = window.setTimeout(runtime.resolveTerminal, optionsRef.current.endTimeoutMs ?? DEFAULT_END_TIMEOUT_MS);
      try {
        runtime.receipt.requestEnd(runtime.socket);
        await runtime.terminalPromise;
      } catch {
        sendError = "录音结束请求发送失败";
      } finally {
        window.clearTimeout(deadline);
      }
    } else {
      sendError = "录音连接中断";
    }
    const warning = runtime.receipt.finish(sendError);
    dispose(runtime);
    if (runtimeRef.current !== runtime) return;
    runtimeRef.current = null;
    updateState({
      phase: interruption ? "error" : "ended",
      captureInterrupted: Boolean(interruption),
      asrReady: false,
      inputLevel: 0,
      error: interruption ?? warning,
      recordingWarning: warning,
      confirmedDurationMs: runtime.receipt.confirmedDurationMs,
      statusMessage: interruption ?? warning ?? "录音已安全封存，正在整理",
    });
  }, [closeAudio, dispose, flushQueue, queueOrSend, updateState]);

  // A track can disappear just before the user clicks End. Join its pending
  // receipt instead of ending the meeting while the last frames are in flight.
  const closing = useRef<Promise<void> | null>(null);
  const finishCapture = useCallback((interruption?: string) => {
    if (closing.current) return closing.current;
    closing.current = drainCapture(interruption).finally(() => { closing.current = null; });
    return closing.current;
  }, [drainCapture]);
  const end = useCallback(() => finishCapture(), [finishCapture]);

  const allInputsLost = lostAllInputs(state);
  useEffect(() => {
    if (!allInputsLost) return;
    // Drain queued PCM through the same receipt path as a manual stop. Keep the meeting open.
    const waitingForAsr = state.phase === "starting" && runtimeRef.current?.socket?.readyState === WebSocket.OPEN;
    if (waitingForAsr || ["recording", "paused", "reconnecting"].includes(state.phase)) {
      void finishCapture(state.webAudioMode === "meeting_audio"
        ? "电脑声音共享已停止，收音已中断。请点「立即恢复录音」并重新共享电脑声音。"
        : "收音已中断，请重新连接设备后恢复录音。");
    }
  }, [allInputsLost, state.webAudioMode, state.phase, finishCapture]);

  const acknowledgeCommitted = useCallback((segmentIds: Iterable<string>) => {
    const committed = new Set(segmentIds);
    setState((current) => current.activePartial && committed.has(current.activePartial.segmentId)
      ? { ...current, activePartial: null }
      : current);
  }, []);

  useEffect(() => {
    if (!runtimeRef.current || !["recording", "paused", "starting", "connecting", "reconnecting"].includes(state.phase)) return;
    const timer = window.setInterval(() => {
      const runtime = runtimeRef.current;
      if (runtime && !runtime.disposed) updateState({ elapsedMs: elapsed(runtime) });
    }, 500);
    return () => window.clearInterval(timer);
  }, [state.phase, updateState]);

  useEffect(() => {
    const cleanup = () => {
      const runtime = runtimeRef.current;
      if (!runtime) return;
      dispose(runtime);
      runtimeRef.current = null;
    };
    // A dirty draft can cancel beforeunload. Only pagehide confirms departure.
    const onPageHide = () => {
      if (!runtimeRef.current) return;
      cleanup();
      const message = "离开页面后收音已中断，请恢复录音并核对已保存时长。";
      updateState({ phase: "error", captureInterrupted: true, error: message, statusMessage: message, inputLevel: 0, asrReady: false });
    };
    window.addEventListener("pagehide", onPageHide);
    return () => {
      window.removeEventListener("pagehide", onPageHide);
      cleanup();
    };
  }, [dispose, updateState]);

  return { state, start, togglePause, end, acknowledgeCommitted };
}
