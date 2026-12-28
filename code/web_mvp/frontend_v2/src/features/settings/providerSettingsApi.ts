import { parseProviderProbeResult, type ProviderProbeStatus, type ProviderProbeResult, type ProviderStatus } from "../../api/schema";
import { resolveTauriInvoke } from "../../desktop/tauri";

export type ProviderApiStyle = "chat_completions" | "responses";

export function sameServiceOrigin(previous: string | null, next: string): boolean {
  if (!previous) return false;
  try {
    const saved = new URL(previous);
    const draft = new URL(next);
    return (draft.protocol === "https:" || draft.protocol === "http:") && saved.origin === draft.origin;
  } catch {
    return false;
  }
}

export interface ProviderConfigResponse {
  command_status: "ok" | "error";
  config_source?: "web" | "environment" | "none";
  experimental_pi_visible?: boolean;
  configured: boolean;
  api_key_present: boolean;
  base_url: string | null;
  model: string | null;
  realtime_model: string | null;
  realtime_model_source?: string | null;
  realtime_model_explicit?: boolean;
  realtime_model_warning?: string | null;
  correction_model: string | null;
  correction_model_source?: string | null;
  correction_model_explicit?: boolean;
  correction_model_warning?: string | null;
  api_style: ProviderApiStyle | null;
  provider_label: string;
  runtime_synced: boolean;
  probe_status?: ProviderProbeStatus;
  errors: string[];
}

interface CostBreakdown {
  tokens?: number;
  total_tokens?: number;
}

export interface CostStatsResponse {
  currentSession?: number | null;
  today?: number | null;
  month?: number | null;
  breakdown?: CostBreakdown[];
  currency?: string;
  costStatus?: string;
  estimated?: boolean;
  currentSessionTokens?: number | null;
  todayTokens?: number | null;
  current_session_tokens?: number | null;
  today_tokens?: number | null;
}

export type ProviderPhase = "loading" | "unavailable" | "unconfigured" | "saved" | "configured" | "error";
export type ProviderConnectionState = "testing" | "connected" | "slow" | "unknown" | "failed" | "untested" | "unconfigured";

const DEFAULT_BASE_URL = "https://api.deepseek.com";
export const DEFAULT_MODEL = "deepseek-flash";

export const emptyResponse: ProviderConfigResponse = {
  experimental_pi_visible: false,
  command_status: "ok",
  configured: false,
  api_key_present: false,
  base_url: null,
  model: null,
  realtime_model: null,
  realtime_model_source: "not_configured",
  realtime_model_explicit: false,
  realtime_model_warning: null,
  correction_model: null,
  correction_model_source: "not_configured",
  correction_model_explicit: false,
  correction_model_warning: null,
  api_style: null,
  provider_label: "openai_compatible_gateway",
  runtime_synced: false,
  errors: [],
};

export const emptyProviderStatus: ProviderStatus = {
  configured: false,
  runtime_synced: false,
  probe_status: "not_run",
  model: null,
  realtime_model: null,
  operational: null,
  realtime_ready: null,
  probe_latency_ms: null,
  probe_usage: null,
  realtime_cutoff_ms: 2_500,
};

export function phaseFor(response: ProviderConfigResponse, status: ProviderStatus): ProviderPhase {
  if (response.command_status !== "ok") return "error";
  if (!status.configured) return "unconfigured";
  return status.runtime_synced ? "configured" : "saved";
}

export function responseError(response: ProviderConfigResponse, fallback: string): Error {
  return new Error(response.errors.filter(Boolean).join("；") || fallback);
}

function editableRealtimeModel(response: ProviderConfigResponse): string {
  if (response.realtime_model_explicit === false) return "";
  return response.realtime_model ?? response.model ?? "";
}

function editableCorrectionModel(response: ProviderConfigResponse): string {
  if (response.correction_model_explicit === false) return "";
  return response.correction_model ?? response.model ?? "";
}

export function statusAfterProbe(
  base: ProviderStatus,
  probeResult: ProviderProbeResult | null,
): ProviderStatus {
  return {
    ...base,
    // A successful HTTP response without a valid readiness contract is not a
    // successful probe. Keep the runtime connected, but require a fresh test.
    probe_status: probeResult ? "succeeded" : "not_run",
    operational: probeResult?.operational ?? null,
    realtime_ready: probeResult?.realtime_ready ?? null,
    probe_latency_ms: probeResult?.probe_latency_ms ?? null,
    probe_usage: probeResult?.usage ?? null,
    realtime_cutoff_ms: probeResult?.realtime_cutoff_ms ?? base.realtime_cutoff_ms,
  };
}

export function probeSuccessMessage(probeResult: ProviderProbeResult | null, suffix = ""): string {
  if (probeResult?.realtime_ready === true) return `模型工具调用通过，Pi 实时链路待验收${suffix}`;
  if (probeResult?.realtime_ready === false) return `模型可调用工具，但超过实时窗口${suffix}`;
  return `Provider 已连接，模型工具调用待确认${suffix}`;
}

export async function requestJson<T>(path: string, patch?: { enabled: boolean }): Promise<T> {
  const response = await fetch(path, {
    method: patch ? "PATCH" : "GET",
    headers: { Accept: "application/json", ...(patch && { "Content-Type": "application/json" }) },
    ...(patch && { body: JSON.stringify(patch) }),
  });
  const body = await response.json().catch(() => null) as { detail?: { message?: unknown } } | null;
  if (!response.ok) {
    const detailMessage = typeof body?.detail?.message === "string" ? body.detail.message : null;
    throw new Error(detailMessage ?? `请求失败（${response.status}）`);
  }
  return body as T;
}

export async function requestWebProviderConfig(
  method: "GET" | "PUT" | "DELETE",
  payload?: Record<string, unknown>,
): Promise<ProviderConfigResponse> {
  const response = await fetch("/providers/config", {
    method,
    headers: {
      Accept: "application/json",
      ...(payload ? { "Content-Type": "application/json" } : {}),
    },
    ...(payload ? { body: JSON.stringify(payload) } : {}),
  });
  const body = await response.json().catch(() => null) as ProviderConfigResponse & {
    detail?: { message?: unknown };
  } | null;
  if (!response.ok) {
    const detailMessage = typeof body?.detail?.message === "string" ? body.detail.message : null;
    throw new Error(detailMessage ?? `请求失败（${response.status}）`);
  }
  return body as ProviderConfigResponse;
}

export async function requestProbe(scope: "text" | "pi_tool_call") {
  const response = await fetch(scope === "text" ? "/providers/llm/probe?scope=text" : "/providers/llm/probe", {
    method: "POST",
    headers: { "X-Meeting-Copilot-Verification": "1" },
  });
  const body = await response.json().catch(() => null) as {
    ok?: boolean; operational?: boolean; probe_kind?: string;
    detail?: { message?: unknown };
  } | null;
  if (!response.ok) {
    const detailMessage = typeof body?.detail?.message === "string" ? body.detail.message : null;
    throw new Error(detailMessage ?? `连接测试失败（${response.status}）`);
  }
  return body;
}

export function piProbeResult(body: unknown): ProviderProbeResult | null {
  try {
    return parseProviderProbeResult(body);
  } catch {
    // Older sidecars returned only {ok:true}. The connection result remains
    // useful, but readiness must stay unknown until a full probe is available.
    return null;
  }
}

export function connectionDraft(config: ProviderConfigResponse) {
  return {
    baseUrl: config.base_url ?? DEFAULT_BASE_URL,
    model: config.model ?? DEFAULT_MODEL,
    realtimeModel: editableRealtimeModel(config),
    correctionModel: editableCorrectionModel(config),
    apiStyle: config.api_style ?? "chat_completions",
    apiKey: "",
  };
}

export type ConnectionDraft = ReturnType<typeof connectionDraft>;

export async function readProviderConfig(sync = false) {
  const invoke = resolveTauriInvoke();
  return invoke
    ? invoke<ProviderConfigResponse>(sync ? "provider_config_sync" : "provider_config_status")
    : requestWebProviderConfig("GET");
}

export async function saveProviderConfig(draft: ConnectionDraft) {
  const invoke = resolveTauriInvoke();
  const baseUrl = draft.baseUrl.trim();
  const model = draft.model.trim();
  // Both adapters need explicit nulls to remove saved overrides.
  const realtimeModel = draft.realtimeModel.trim() || null;
  const correctionModel = draft.correctionModel.trim() || null;
  const response = invoke
    ? await invoke<ProviderConfigResponse>("provider_config_save", {
      baseUrl, apiKey: draft.apiKey, model, realtimeModel, correctionModel, apiStyle: draft.apiStyle,
    })
    : await requestWebProviderConfig("PUT", {
      base_url: baseUrl,
      api_key: draft.apiKey.trim() || null,
      model,
      realtime_model: realtimeModel,
      correction_model: correctionModel,
      api_style: draft.apiStyle,
    });
  if (response.command_status !== "ok") throw responseError(response, "AI 配置保存失败");
  const synced = response.runtime_synced ? response : await readProviderConfig(true);
  if (synced.command_status !== "ok" || !synced.runtime_synced) {
    throw responseError(synced, "AI 配置连接失败");
  }
  return synced;
}
