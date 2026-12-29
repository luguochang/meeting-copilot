import type { NativeCaptureHealthFields } from "../../desktop/nativeCaptureHealth";
export interface NativeMicProbeResponse {
  command_status?: string;
  probe_status?: "receiving_audio" | "silent" | "permission_denied" | "no_device" | "audible" | "device_unavailable" | "error";
  sampled?: boolean;
  rms?: number;
  peak_rms?: number;
  level?: number;
  duration_ms?: number;
  helper_present?: boolean;
  errors?: string[];
}

export interface NativeSystemAudioPrepareResponse extends NativeCaptureHealthFields {
  command_status?: string;
  status?: string;
  source?: string;
  helper_present?: boolean;
  fallback_source?: string | null;
  errors?: string[];
}
interface BrowserInputProbe {
  rms: number;
  peakRms: number;
  level: number;
  durationMs: number;
}

export type MicrophoneProbeStatus = "permission_denied" | "no_device" | "silent" | "receiving_audio";
export type InputCheck = "idle" | "checking" | MicrophoneProbeStatus | "error";
export type BrowserInputCheckStage = "idle" | "permission" | "sampling";
export type SystemAudioCheck = "idle" | "checking" | "available" | "failed";
const MICROPHONE_PROBE_DURATION_MS = 2_500;
const MICROPHONE_PERMISSION_TIMEOUT_MS = 8_000;
const MICROPHONE_AUDIO_CONTEXT_TIMEOUT_MS = 1_500;
const MICROPHONE_AUDIO_CONTEXT_CLOSE_TIMEOUT_MS = 500;
export const NATIVE_CAPTURE_REQUEST_TIMEOUT_MS = 5_000;
export const AUDIBLE_RMS_THRESHOLD = 0.002;
export function operationWithTimeout<T>(
  operation: () => PromiseLike<T>,
  timeoutMs: number,
  timeoutError: () => Error,
): Promise<T> {
  return new Promise((resolve, reject) => {
    let settled = false;
    const settle = (handler: () => void) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      handler();
    };
    const timer = window.setTimeout(() => settle(() => reject(timeoutError())), timeoutMs);
    let request: PromiseLike<T>;
    try {
      request = operation();
    } catch (error) {
      settle(() => reject(error));
      return;
    }
    Promise.resolve(request).then(
      (value) => settle(() => resolve(value)),
      (error) => settle(() => reject(error)),
    );
  });
}

export async function sampleBrowserInputLevel(
  stream: MediaStream,
  onFrame?: (rms: number, level: number) => void,
  signal?: AbortSignal,
): Promise<BrowserInputProbe> {
  const AudioContextCtor = window.AudioContext
    ?? (window as typeof window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AudioContextCtor) throw new Error("当前环境无法读取麦克风电平");
  let context: AudioContext | null = null;
  try {
    context = new AudioContextCtor();
    if (context.state === "suspended") {
      await operationWithTimeout(
        () => context!.resume(),
        MICROPHONE_AUDIO_CONTEXT_TIMEOUT_MS,
        () => {
          const timeout = new Error("麦克风音频上下文启动超时，请检查浏览器页面权限后重试");
          timeout.name = "AudioContextTimeoutError";
          return timeout;
        },
      );
    }
    const analyser = context.createAnalyser();
    analyser.fftSize = 1_024;
    const source = context.createMediaStreamSource(stream);
    source.connect(analyser);
    const values = new Float32Array(analyser.fftSize);
    let sumSquares = 0;
    let sampleCount = 0;
    let peakRms = 0;
    const startedAt = Date.now();
    const deadline = startedAt + MICROPHONE_PROBE_DURATION_MS;
    while (Date.now() < deadline) {
      if (signal?.aborted) throw new DOMException("麦克风检查已取消", "AbortError");
      analyser.getFloatTimeDomainData(values);
      let frameSquares = 0;
      for (const value of values) frameSquares += value * value;
      const frameRms = Math.sqrt(frameSquares / values.length);
      sumSquares += frameSquares;
      sampleCount += values.length;
      peakRms = Math.max(peakRms, frameRms);
      onFrame?.(frameRms, Math.min(1, frameRms * 6));
      await new Promise((resolve) => window.setTimeout(resolve, 100));
    }
    if (sampleCount === 0) throw new Error("麦克风没有返回可采样的音频");
    return {
      rms: Math.sqrt(sumSquares / sampleCount),
      peakRms,
      level: Math.min(1, peakRms * 6),
      durationMs: Date.now() - startedAt,
    };
  } catch (error) {
    // Keep bounded startup failures actionable; generic analyser failures use
    // the compact probe error shown by the dialog.
    if (error instanceof Error && error.name === "AudioContextTimeoutError") throw error;
    throw new Error("无法读取麦克风输入电平");
  } finally {
    if (context) {
      await operationWithTimeout(
        () => context!.close(),
        MICROPHONE_AUDIO_CONTEXT_CLOSE_TIMEOUT_MS,
        () => new Error("麦克风音频上下文关闭超时"),
      ).catch(() => undefined);
    }
  }
}

/**
 * Browser permission prompts can remain pending while a Mac is locked or the
 * browser has lost its capture permission. Bound the request and stop a late
 * stream so a failed preflight cannot leave the microphone open invisibly.
 */
export function requestBrowserMicrophone(
  constraints: MediaStreamConstraints,
  signal?: AbortSignal,
): Promise<MediaStream> {
  return new Promise((resolve, reject) => {
    let settled = false;
    let request: Promise<MediaStream>;
    const stopLateStream = (stream: MediaStream) => {
      stream.getTracks().forEach((track) => track.stop());
    };
    const settle = (handler: () => void) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      signal?.removeEventListener("abort", abortRequest);
      handler();
    };
    const abortRequest = () => settle(() => reject(new DOMException("麦克风检查已取消", "AbortError")));
    const timer = window.setTimeout(() => {
      settle(() => reject(new DOMException(
        "麦克风权限请求超时，请解锁设备或在浏览器设置中允许访问后重试",
        "TimeoutError",
      )));
    }, MICROPHONE_PERMISSION_TIMEOUT_MS);
    if (signal?.aborted) {
      abortRequest();
      return;
    }
    signal?.addEventListener("abort", abortRequest, { once: true });
    try {
      request = navigator.mediaDevices.getUserMedia(constraints);
    } catch (error) {
      settle(() => reject(error));
      return;
    }
    request.then(
      (stream) => {
        if (settled) {
          stopLateStream(stream);
          return;
        }
        settle(() => resolve(stream));
      },
      (error) => settle(() => reject(error)),
    );
  });
}

export function browserMicrophoneError(error: unknown): { status: MicrophoneProbeStatus | "error"; message: string } {
  const name = error instanceof DOMException
    ? error.name
    : typeof error === "object" && error && "name" in error
      ? String(error.name)
      : "";
  if (name === "NotAllowedError" || name === "SecurityError") {
    return {
      status: "permission_denied",
      message: "麦克风权限被拒绝，请在系统或浏览器设置中允许访问",
    };
  }
  if (name === "TimeoutError") {
    return {
      status: "error",
      message: "麦克风权限请求超时，请解锁设备或在浏览器设置中允许访问后重试",
    };
  }
  if (name === "AudioContextTimeoutError") {
    return {
      status: "error",
      message: error instanceof Error
        ? error.message
        : "麦克风音频上下文启动超时，请检查浏览器页面权限后重试",
    };
  }
  if (["NotFoundError", "DevicesNotFoundError", "NotReadableError", "TrackStartError"].includes(name)) {
    return { status: "no_device", message: "没有可用的麦克风设备" };
  }
  return { status: "error", message: error instanceof Error ? error.message : "麦克风检查失败" };
}

export function normalizeNativeProbeStatus(response: NativeMicProbeResponse): MicrophoneProbeStatus | "error" {
  if (response.probe_status === "audible") return "receiving_audio";
  if (response.probe_status === "device_unavailable") return "no_device";
  if (["receiving_audio", "silent", "permission_denied", "no_device"].includes(String(response.probe_status))) {
    return response.probe_status as MicrophoneProbeStatus;
  }
  return "error";
}

export function nativeProbeError(response: NativeMicProbeResponse): string {
  const status = normalizeNativeProbeStatus(response);
  if (status === "permission_denied") {
    return "麦克风权限被拒绝，请在系统设置中允许访问";
  }
  if (status === "no_device") return "没有可用的麦克风设备";
  return response.errors?.filter(Boolean).join("；") || "麦克风检查失败";
}
