import { fetchProviderStatus, fetchAsrRuntimeStatus } from "../../api/client";
import { parseProviderStatus, reconcileProviderStatus, type DesktopProviderStatusLike,
  type RealtimeProviderCircuitStatus, type ProviderStatus } from "../../api/schema";
import { resolveTauriInvoke } from "../../desktop/tauri";
import { dualTrackStatus } from "../../desktop/dualTrackAdapter";
import { NATIVE_CAPTURE_REQUEST_TIMEOUT_MS, operationWithTimeout } from "./preflightMicrophone";
export interface StoragePreflight {
  allowed: boolean;
  reason_code?: string | null;
  writable_capacity_bytes?: number;
  estimated_meeting_bytes?: number;
}

export interface ProviderHealth {
  llm?: {
    configured?: boolean;
    runtime_synced?: boolean;
    probe_status?: "not_run" | "probing" | "succeeded" | "failed";
    text_probe_status?: ProviderStatus["text_probe_status"];
    provider?: string;
    model?: string;
    operational?: boolean | null;
    realtime_ready?: boolean | null;
    probe_latency_ms?: number | null;
    probe_usage?: {
      prompt_tokens: number;
      completion_tokens: number;
      total_tokens: number;
    } | null;
    realtime_cutoff_ms?: number | null;
  };
  asr?: {
    realtime_asr_available?: boolean;
    file_asr_available?: boolean;
    realtime_providers?: string[];
  };
  cost_policy?: {
    remote_asr_default_enabled?: boolean;
    raw_audio_uploaded_by_default?: boolean;
  };
  realtime_circuit?: RealtimeProviderCircuitStatus | null;
}
export interface SelectableAudioDevice {
  deviceId: string;
  label: string;
  isDefault: boolean;
}

interface WindowsAudioDeviceResponse {
  devices?: Array<{
    endpoint_id?: string;
    display_name?: string;
    is_default?: boolean;
  }>;
}

interface PreflightDevices {
  microphones: SelectableAudioDevice[];
  systemAudio: SelectableAudioDevice[];
}
const PREFLIGHT_REQUEST_TIMEOUT_MS = 8_000;
const BROWSER_DEVICE_LIST_TIMEOUT_MS = 1_000;
export function formatBytes(value: number | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) return "容量未知";
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(1)} GB`;
  return `${Math.round(value / 1024 ** 2)} MB`;
}
export function generalModelStatus(status: ProviderStatus | null): string | null {
  if (!status?.runtime_synced || !status.text_probe_status) return null;
  const model = status.model ?? "通用模型";
  if (status.text_probe_status === "succeeded") return `通用模型文字响应正常 · ${model}`;
  if (status.text_probe_status === "failed") return `${model} 文字连接测试失败，可在 AI 设置中重试。会议仍可录音和转写。`;
  if (status.text_probe_status === "probing") return `正在测试通用模型 · ${model}`;
  return `${model} 已配置，尚未测试文字响应。`;
}

function providerStatusFromHealth(health: ProviderHealth): ProviderStatus {
  try {
    return parseProviderStatus({
      ...health.llm,
      realtime_circuit: health.realtime_circuit,
    });
  } catch {
    const configured = health.llm?.configured === true;
    const probeFailed = health.llm?.probe_status === "failed";
    const rawCutoff = health.llm?.realtime_cutoff_ms;
    const realtimeCutoffMs = typeof rawCutoff === "number"
      && Number.isFinite(rawCutoff)
      && Number.isInteger(rawCutoff)
      && rawCutoff > 0
      ? rawCutoff
      : 2_500;
    return {
      configured,
      runtime_synced: health.llm?.runtime_synced === true,
      // A malformed success payload is not evidence of a successful probe.
      // Preserve an explicit failure, but force all other parse failures to
      // the unknown/pending state.
      probe_status: probeFailed ? "failed" : "not_run",
      model: health.llm?.model ?? null,
      realtime_model: health.llm?.model ?? null,
      operational: probeFailed ? false : null,
      realtime_ready: probeFailed ? false : null,
      probe_latency_ms: null,
      probe_usage: null,
      realtime_cutoff_ms: realtimeCutoffMs,
      realtime_circuit: health.realtime_circuit ?? null,
    };
  }
}

async function responseJson<T>(response: Response): Promise<T> {
  const body = await response.json().catch(() => null);
  if (!response.ok || !body) {
    if (response.status === 404) {
      throw new Error("当前页面连接的会议服务版本不匹配，请打开正在运行的本地会议服务后重试");
    }
    if (response.status >= 500) {
      throw new Error(`会议服务暂时不可用（${response.status}），请确认本地服务仍在运行后重试`);
    }
    throw new Error(`预检请求失败（${response.status}）`);
  }
  return body as T;
}

export function preflightErrorMessage(error: unknown): string {
  if (error instanceof Error) {
    if (error.name === "TypeError" || /failed to fetch|networkerror|load failed/i.test(error.message)) {
      return "无法连接本地会议服务，请确认当前页面地址对应的会议服务已启动后重试";
    }
    return error.message;
  }
  return "会前检查失败";
}

function windowsAudioDevices(response: WindowsAudioDeviceResponse | null): SelectableAudioDevice[] {
  if (!Array.isArray(response?.devices)) return [];
  return response.devices.flatMap((device) => {
    const deviceId = String(device.endpoint_id ?? "").trim();
    if (!deviceId) return [];
    return [{
      deviceId,
      label: String(device.display_name ?? "").trim() || "Windows audio device",
      isDefault: device.is_default === true,
    }];
  });
}

async function browserAudioDevices(): Promise<PreflightDevices> {
  // The picker is optional. Only an explicit microphone check or recording should request access.
  const devices = await operationWithTimeout(
    () => navigator.mediaDevices?.enumerateDevices?.() ?? Promise.resolve([]),
    BROWSER_DEVICE_LIST_TIMEOUT_MS,
    () => new Error("麦克风设备枚举超时"),
  ).catch(() => []);
  return {
    microphones: devices
      .filter((device) => device.kind === "audioinput")
      .map((device) => ({
        deviceId: device.deviceId,
        label: device.label,
        isDefault: device.deviceId === "default",
      })),
    systemAudio: [],
  };
}

export async function readPreflight() {
  const invoke = resolveTauriInvoke();
  const providerDetails = Promise.all([
    operationWithTimeout(
      () => fetchProviderStatus(),
      PREFLIGHT_REQUEST_TIMEOUT_MS,
      () => new Error("AI 状态检查超时"),
    ).catch(() => null),
    invoke
      ? operationWithTimeout(
        () => invoke<DesktopProviderStatusLike>("provider_config_status"),
        NATIVE_CAPTURE_REQUEST_TIMEOUT_MS,
        () => new Error("桌面 AI 配置检查超时"),
      ).then((value) => (
        typeof value.configured === "boolean" ? value : null
      )).catch(() => null)
      : Promise.resolve(null),
  ]);
  const [storageResult, providerResult, deviceResult, dualTrackResult, asrResult] = await Promise.all([
    operationWithTimeout(
      () => fetch("/v2/storage/preflight").then((response) => responseJson<StoragePreflight>(response)),
      PREFLIGHT_REQUEST_TIMEOUT_MS,
      () => new Error("本地存储检查超时，请确认会议服务正在运行后重试"),
    ),
    operationWithTimeout(
      () => fetch("/providers/health").then((response) => responseJson<ProviderHealth>(response)),
      PREFLIGHT_REQUEST_TIMEOUT_MS,
      () => new Error("本地服务状态检查超时"),
    ).catch(() => null),
    invoke
      ? Promise.all([
        operationWithTimeout(
          () => invoke<WindowsAudioDeviceResponse>("windows_audio_devices", { flow: "microphone" }),
          NATIVE_CAPTURE_REQUEST_TIMEOUT_MS,
          () => new Error("麦克风设备枚举超时"),
        ).catch(() => null),
        operationWithTimeout(
          () => invoke<WindowsAudioDeviceResponse>("windows_audio_devices", { flow: "render_loopback" }),
          NATIVE_CAPTURE_REQUEST_TIMEOUT_MS,
          () => new Error("系统音频设备枚举超时"),
        ).catch(() => null),
      ]).then(([microphones, systemAudio]): PreflightDevices => ({
        microphones: windowsAudioDevices(microphones),
        systemAudio: windowsAudioDevices(systemAudio),
      }))
      : browserAudioDevices(),
    invoke
      ? operationWithTimeout(
        () => dualTrackStatus(),
        NATIVE_CAPTURE_REQUEST_TIMEOUT_MS,
        () => new Error("双轨能力检查超时"),
      ).catch(() => null)
      : Promise.resolve(null),
    fetchAsrRuntimeStatus(),
  ]);
  const resolveProvider = async () => {
    const [runtimeStatus, desktopStatus] = await providerDetails;
    return reconcileProviderStatus(
      desktopStatus, runtimeStatus ?? (providerResult ? providerStatusFromHealth(providerResult) : null),
    );
  };
  return { storageResult, providerResult, deviceResult, dualTrackResult, asrResult, resolveProvider };
}
