import {
  AlertTriangle,
  Check,
  CheckCircle2,
  KeyRound,
  LoaderCircle,
  Settings,
  Trash2,
  X,
} from "lucide-react";
import { type FormEvent, type ReactNode, useCallback, useEffect, useId, useState } from "react";
import { createPortal } from "react-dom";
import { fetchProviderStatus } from "../../api/client";
import {
  parseProviderProbeResult,
  reconcileProviderStatus,
  type ProviderProbeStatus,
  type ProviderProbeResult,
  type ProviderStatus,
  type ProviderLaneStatus,
} from "../../api/schema";
import { resolveTauriInvoke } from "../../desktop/tauri";
import { useModalDialog } from "../../components/useModalDialog";

type ProviderApiStyle = "chat_completions" | "responses";

function sameServiceOrigin(previous: string | null, next: string): boolean {
  if (!previous) return false;
  try {
    const saved = new URL(previous);
    const draft = new URL(next);
    return (draft.protocol === "https:" || draft.protocol === "http:") && saved.origin === draft.origin;
  } catch {
    return false;
  }
}

function laneLabel(lane: ProviderLaneStatus): string {
  if (!lane.configured) return "未配置";
  if (!lane.enabled) return "已关闭";
  if (lane.circuit_status === "open" || lane.circuit_status === "half_open") return "暂不可用";
  if (lane.circuit_status === "unknown") return "状态未知";
  if (lane.probe_scope === "realtime_model_tool_call" && lane.probe_status === "succeeded") return "工具调用通过";
  if (lane.probe_status === "failed") return "测试失败";
  return "已配置，待专项验证";
}

const laneNames = {
  answer: "即时回答", pi_realtime: "主动提醒", pi_deep: "深入建议", direct_semantic: "结构化整理", correction: "文字校对",
} as const;
const resultLabels: Record<string, string> = {
  success: "请求完成", timeout: "请求超时", rate_limit: "请求限流", provider_5xx: "服务错误",
  transport_error: "连接错误", cancelled: "请求已取消", validation_error: "结果校验失败", failed: "请求失败",
};

interface ProviderConfigResponse {
  command_status: "ok" | "error";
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

interface CostStatsResponse {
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

type ProviderPhase = "loading" | "unavailable" | "unconfigured" | "saved" | "configured" | "error";
type ProviderConnectionState = "testing" | "connected" | "slow" | "unknown" | "failed" | "untested" | "unconfigured";

const DEFAULT_BASE_URL = "https://api.deepseek.com";
const BASE_URL_PLACEHOLDER = "https://api.example.com/v1";
const DEFAULT_MODEL = "deepseek-flash";

const emptyResponse: ProviderConfigResponse = {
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

const emptyProviderStatus: ProviderStatus = {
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

function phaseFor(response: ProviderConfigResponse, status: ProviderStatus): ProviderPhase {
  if (response.command_status !== "ok") return "error";
  if (!status.configured) return "unconfigured";
  return status.runtime_synced ? "configured" : "saved";
}

function responseError(response: ProviderConfigResponse, fallback: string): Error {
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

function statusAfterProbe(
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

function probeSuccessMessage(probeResult: ProviderProbeResult | null, suffix = ""): string {
  if (probeResult?.realtime_ready === true) return `模型工具调用通过，Pi 实时链路待验收${suffix}`;
  if (probeResult?.realtime_ready === false) return `模型可调用工具，但超过实时窗口${suffix}`;
  return `Provider 已连接，模型工具调用待确认${suffix}`;
}

async function requestJson<T>(path: string, patch?: { enabled: boolean }): Promise<T> {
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

async function requestWebProviderConfig(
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

function formatTokenCount(value: number): string {
  return new Intl.NumberFormat("zh-CN").format(value);
}

async function requestProbe(scope: "text" | "pi_tool_call") {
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

function piProbeResult(body: unknown): ProviderProbeResult | null {
  try {
    return parseProviderProbeResult(body);
  } catch {
    // Older sidecars returned only {ok:true}. The connection result remains
    // useful, but readiness must stay unknown until a full probe is available.
    return null;
  }
}

function formatCost(value: number, currency: string): string {
  if (currency === "CNY") return `¥${value.toFixed(2)}`;
  return `${value.toFixed(4)} ${currency}`;
}

function monthlyTokenCount(stats: CostStatsResponse | null): number | null {
  if (!stats?.breakdown?.length) return null;
  return stats.breakdown.reduce((total, item) => total + (item.tokens ?? item.total_tokens ?? 0), 0);
}

function periodTokenCount(stats: CostStatsResponse | null, period: "currentSession" | "today"): number | null {
  if (!stats) return null;
  const value = period === "currentSession"
    ? stats.currentSessionTokens ?? stats.current_session_tokens
    : stats.todayTokens ?? stats.today_tokens;
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function costDisplay(
  stats: CostStatsResponse | null,
  period: "currentSession" | "today",
  label: string,
): string {
  if (!stats) return "读取中...";
  const value = stats[period];
  if (
    typeof value === "number"
    && Number.isFinite(value)
    && (stats.costStatus === "estimated" || stats.estimated === true)
  ) {
    return `${label}估算费用 ${formatCost(value, stats.currency ?? "CNY")}`;
  }
  const tokens = periodTokenCount(stats, period);
  if (tokens !== null) return `${label}已记录 ${formatTokenCount(tokens)} token`;
  if (stats.costStatus === "unavailable") return "已记录 token，未配置单价，无法估算";
  return `${label}暂无记录`;
}

function hasUsageData(stats: CostStatsResponse | null): boolean {
  if (!stats) return false;
  return [
    stats.currentSession,
    stats.today,
    periodTokenCount(stats, "currentSession"),
    periodTokenCount(stats, "today"),
    monthlyTokenCount(stats),
  ].some((value) => typeof value === "number" && Number.isFinite(value) && value > 0);
}

function AiFeatureSwitch({ endpoint, label, description, onChange, children }: {
  endpoint: string;
  label: string;
  description: string;
  onChange: () => void;
  children?: ReactNode;
}) {
  const descriptionId = useId();
  const [value, setValue] = useState<{ enabled: boolean; available?: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setValue(await requestJson<{ enabled: boolean; available?: boolean }>(endpoint));
    } catch {
      setError("读取失败");
    }
  }, [endpoint]);

  useEffect(() => { void load(); }, [load]);

  const save = async (enabled: boolean) => {
    setBusy(true);
    setError(null);
    try {
      setValue(await requestJson<{ enabled: boolean; available?: boolean }>(endpoint, { enabled }));
      onChange();
    } catch {
      setError("保存失败，请重试");
    } finally {
      setBusy(false);
    }
  };

  return <div className="provider-feature-row">
    <label className="provider-feature-toggle">
      <span>{label}</span>
      <input type="checkbox" role="switch" aria-describedby={descriptionId} checked={value?.enabled ?? false}
        disabled={!value || value.available === false || busy}
        onChange={(event) => void save(event.currentTarget.checked)} />
    </label>
    <p id={descriptionId}>{description}</p>
    {value?.enabled && value.available !== false ? children : null}
    {value?.available === false ? <small>当前服务不可用</small> : null}
    {error ? <small role="status">{error}{!value ? (
      <> <button type="button" className="secondary-button" onClick={() => void load()}>重试</button></>
    ) : null}</small> : null}
  </div>;
}

export function ProviderSettingsControl({ onFeatureChanged }: { onFeatureChanged?: () => void }) {
  const [open, setOpen] = useState(false);
  const [phase, setPhase] = useState<ProviderPhase>("loading");
  const [config, setConfig] = useState<ProviderConfigResponse>(emptyResponse);
  const [providerStatus, setProviderStatus] = useState<ProviderStatus>(emptyProviderStatus);
  const [baseUrl, setBaseUrl] = useState(DEFAULT_BASE_URL);
  const [model, setModel] = useState(DEFAULT_MODEL);
  const [realtimeModel, setRealtimeModel] = useState("");
  const [correctionModel, setCorrectionModel] = useState("");
  const [apiStyle, setApiStyle] = useState<ProviderApiStyle>("chat_completions");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState<"save" | "probe" | "piProbe" | "clear" | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [costStats, setCostStats] = useState<CostStatsResponse | null>(null);
  const [confirmingClear, setConfirmingClear] = useState(false);
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const [editingConnection, setEditingConnection] = useState(false);
  const [confirmingClose, setConfirmingClose] = useState(false);
  const [dirty, setDirty] = useState(false);
  const showConnectionForm = phase !== "unavailable" && (!config.configured || editingConnection);
  const canReuseKey = config.api_key_present && sameServiceOrigin(config.base_url, baseUrl);
  const changedService = config.api_key_present && !canReuseKey;
  const missingRequiredKey = !canReuseKey && !apiKey.trim();

  const requestClose = useCallback(() => {
    if (busy) return;
    if (dirty) {
      setConfirmingClose(true);
      return;
    }
    setOpen(false);
  }, [busy, dirty]);
  const dialogRef = useModalDialog(open, requestClose, Boolean(busy));

  const refresh = useCallback(async () => {
    const invoke = resolveTauriInvoke();
    try {
      const [response, runtimeStatus] = invoke
        ? await Promise.all([
          invoke<ProviderConfigResponse>("provider_config_status"),
          fetchProviderStatus().catch(() => null),
        ])
        : await Promise.all([
          requestWebProviderConfig("GET"),
          fetchProviderStatus().catch(() => null),
        ]);
      const status = reconcileProviderStatus(response, runtimeStatus);
      setConfig(response);
      setProviderStatus(status);
      setBaseUrl(response.base_url ?? DEFAULT_BASE_URL);
      setModel(response.model ?? DEFAULT_MODEL);
      setRealtimeModel(editableRealtimeModel(response));
      setCorrectionModel(editableCorrectionModel(response));
      setApiStyle(response.api_style ?? "chat_completions");
      setPhase(phaseFor(response, status));
      setError(response.command_status === "ok" ? null : response.errors.join("；"));
      setDirty(false);
    } catch (statusError) {
      setPhase("error");
      setError(statusError instanceof Error ? statusError.message : "AI 配置状态读取失败");
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const loadUsage = useCallback(async () => {
    try {
      setCostStats(await requestJson<CostStatsResponse>("/settings/cost-stats"));
    } catch {
      setCostStats(null);
    }
  }, []);

  useEffect(() => {
    if (open) void loadUsage();
  }, [loadUsage, open]);

  const refreshFeatureStatus = () => {
    void fetchProviderStatus().then(setProviderStatus).catch(() => undefined);
    onFeatureChanged?.();
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    const invoke = resolveTauriInvoke();
    if (busy || missingRequiredKey) return;
    setBusy("save");
    setError(null);
    setMessage(null);
    try {
      const response = invoke
        ? await invoke<ProviderConfigResponse>("provider_config_save", {
          baseUrl: baseUrl.trim(),
          apiKey,
          model: model.trim(),
          realtimeModel: realtimeModel.trim() || null,
          correctionModel: correctionModel.trim() || null,
          apiStyle,
        })
        : await requestWebProviderConfig("PUT", {
          base_url: baseUrl.trim(),
          api_key: apiKey.trim() || null,
          model: model.trim(),
          realtime_model: realtimeModel.trim() || null,
          correction_model: correctionModel.trim() || null,
          api_style: apiStyle,
        });
      if (response.command_status !== "ok") throw responseError(response, "AI 配置保存失败");
      const synced = response.runtime_synced
        ? response
        : invoke
          ? await invoke<ProviderConfigResponse>("provider_config_sync")
          : await requestWebProviderConfig("GET");
      if (synced.command_status !== "ok" || !synced.runtime_synced) {
        throw responseError(synced, "AI 配置连接失败");
      }
      const savedStatus: ProviderStatus = {
        ...providerStatus,
        text_probe_status: "not_run",
        configured: true,
        runtime_synced: true,
        probe_status: "not_run",
        model: synced.model,
        realtime_model: synced.realtime_model ?? synced.model,
        operational: null,
        realtime_ready: null,
        probe_latency_ms: null,
        probe_usage: null,
        realtime_cutoff_ms: providerStatus.realtime_cutoff_ms || 2_500,
        // A new runtime identity invalidates stale circuit state. The next
        // explicit probe fetches the authoritative circuit snapshot.
        realtime_circuit: null,
      };
      setConfig(synced);
      setProviderStatus(savedStatus);
      setPhase("configured");
      setApiKey("");
      setEditingConnection(true);
      setMessage("AI 配置已保存，可测试通用模型的文字响应。");
      onFeatureChanged?.();
      setConfirmingClear(false);
      setConfirmingClose(false);
      setDirty(false);
      await loadUsage();
    } catch (saveError) {
      setPhase("error");
      setError(saveError instanceof Error ? saveError.message : "AI 配置保存失败");
    } finally {
      setBusy(null);
    }
  };

  const probe = async (scope: "text" | "pi_tool_call" = "text") => {
    if (busy || !config.configured) return;
    setBusy(scope === "text" ? "probe" : "piProbe");
    setError(null);
    setMessage(null);
    let probeBaseStatus = providerStatus;
    try {
      if (!providerStatus.runtime_synced) {
        const invoke = resolveTauriInvoke();
        const synced = invoke
          ? await invoke<ProviderConfigResponse>("provider_config_sync")
          : await requestWebProviderConfig("GET");
        if (synced.command_status !== "ok" || !synced.runtime_synced) {
          throw responseError(synced, "AI 配置连接失败");
        }
        setConfig(synced);
        probeBaseStatus = {
          ...providerStatus,
          configured: true,
          runtime_synced: true,
          text_probe_status: "not_run",
          probe_status: "not_run",
          model: synced.model,
          realtime_model: synced.realtime_model ?? synced.model,
          operational: null,
          realtime_ready: null,
          probe_latency_ms: null,
          probe_usage: null,
          realtime_cutoff_ms: 2_500,
        };
        setProviderStatus(probeBaseStatus);
        setPhase(phaseFor(synced, probeBaseStatus));
      }
      const body = await requestProbe(scope);
      if (scope === "text") {
        const verified = body?.ok === true && body.operational === true && body.probe_kind === "text";
        setProviderStatus((current) => ({ ...current, text_probe_status: verified ? "succeeded" : "not_run" }));
        if (!verified) setMessage("服务尚未返回文字连接测试结果。");
      } else {
        const result = piProbeResult(body);
        setProviderStatus(statusAfterProbe(probeBaseStatus, result));
        setMessage(probeSuccessMessage(result));
      }
      setPhase("configured");
      await loadUsage();
    } catch (probeError) {
      if (scope === "text") {
        setProviderStatus((current) => ({ ...current, text_probe_status: "failed" }));
      } else {
        setProviderStatus((current) => current.runtime_synced
          ? { ...current, probe_status: "failed", operational: false,
              realtime_ready: false, probe_latency_ms: null, probe_usage: null }
          : current);
      }
      const failure = probeError instanceof Error ? probeError.message : "连接测试失败";
      setError(scope === "pi_tool_call" ? `Pi 工具测试失败：${failure}` : failure);
    } finally {
      setBusy(null);
    }
  };

  const clear = async () => {
    const invoke = resolveTauriInvoke();
    if (busy) return;
    setBusy("clear");
    setError(null);
    setMessage(null);
    try {
      const response = invoke
        ? await invoke<ProviderConfigResponse>("provider_config_clear")
        : await requestWebProviderConfig("DELETE");
      if (response.command_status !== "ok") throw responseError(response, "AI 配置移除失败");
      setConfig(response);
      setProviderStatus(emptyProviderStatus);
      setPhase("unconfigured");
      setBaseUrl(DEFAULT_BASE_URL);
      setModel(DEFAULT_MODEL);
      setRealtimeModel("");
      setCorrectionModel("");
      setApiStyle("chat_completions");
      setApiKey("");
      setMessage("AI 配置已移除");
      onFeatureChanged?.();
      setConfirmingClear(false);
      setConfirmingClose(false);
      setDirty(false);
    } catch (clearError) {
      setError(clearError instanceof Error ? clearError.message : "AI 配置移除失败");
    } finally {
      setBusy(null);
    }
  };

  const probeSucceeded = providerStatus.probe_status === "succeeded";
  const realtimeReady = probeSucceeded
    && providerStatus.operational === true
    && providerStatus.realtime_ready === true;
  const realtimeSlow = probeSucceeded
    && providerStatus.operational === true
    && providerStatus.realtime_ready === false;
  const realtimeCircuitUnavailable = providerStatus.realtime_circuit?.state === "open"
    || providerStatus.realtime_circuit?.state === "half_open";
  const piConnectionState: ProviderConnectionState = busy === "piProbe"
    ? "testing"
    : realtimeCircuitUnavailable
      || providerStatus.probe_status === "failed"
      || providerStatus.operational === false
      || phase === "error"
      ? "failed"
      : realtimeReady
        ? "connected"
        : realtimeSlow
          ? "slow"
          : providerStatus.probe_status === "succeeded"
            ? "unknown"
            : config.configured
              ? "untested"
              : "unconfigured";

  const textStatus = providerStatus.text_probe_status;
  const connectionState: ProviderConnectionState = busy === "save" || busy === "probe" ? "testing"
    : textStatus === "succeeded" ? "connected" : textStatus === "failed" ? "failed"
    : config.configured ? "untested" : "unconfigured";
  const triggerLabel = phase === "configured"
    ? (connectionState === "connected"
      ? `AI 已连接 · ${providerStatus.model ?? config.model ?? model}`
      : connectionState === "failed"
        ? `AI 连接失败 · ${providerStatus.model ?? config.model ?? model}`
        : "AI 已配置")
    : phase === "saved"
      ? "AI 待连接"
      : phase === "error"
        ? "AI 配置异常"
        : phase === "loading"
          ? "读取 AI 配置"
          : "配置 AI";

  const connectionLabel = connectionState === "testing"
    ? "正在测试通用模型"
    : connectionState === "connected"
      ? "通用模型文字响应正常"
      : connectionState === "failed" ? "连接失败"
        : connectionState === "untested" ? "已保存，待测试" : "尚未配置";

  const realtimeReadinessLabel = piConnectionState === "slow"
    ? `工具调用超过实时窗口${providerStatus.probe_latency_ms !== null
      ? ` · 工具调用 ${providerStatus.probe_latency_ms}ms > 实时窗口 ${providerStatus.realtime_cutoff_ms}ms`
      : ""}`
    : piConnectionState === "connected"
      ? `模型工具调用通过 · Pi 实时链路待验收 · ${providerStatus.probe_latency_ms ?? 0}ms`
      : piConnectionState === "unknown"
        ? "实时性待确认 · 请测试 Pi 工具调用"
        : piConnectionState === "untested"
          ? "尚未测试 Pi 工具调用"
          : realtimeCircuitUnavailable
            ? "连续实时请求失败 · 请测试 Pi 工具调用后恢复"
            : piConnectionState === "failed" ? "Pi 工具测试失败" : null;

  const markConfigChanged = () => {
    setDirty(true);
    setConfirmingClose(false);
    setMessage(null);
    setError(null);
    setProviderStatus((current) => ({
      ...current,
      text_probe_status: "not_run",
      probe_status: "not_run",
      operational: null,
      realtime_ready: null,
      probe_latency_ms: null,
      probe_usage: null,
    }));
  };

  const discardChangesAndClose = () => {
    setOpen(false);
    setDirty(false);
    setConfirmingClose(false);
    setConfirmingClear(false);
    void refresh();
  };

  return (
    <>
      <button
        className={`provider-settings-trigger provider-settings-trigger--${phase}`}
        type="button"
        onClick={() => {
          setConfirmingClear(false);
          setConfirmingClose(false);
          setDiagnosticsOpen(false);
          setEditingConnection(false);
          setOpen(true);
        }}
        aria-label="打开 AI 设置"
        title={triggerLabel}
      >
        {phase === "loading" ? <LoaderCircle className="spin" size={16} /> : <Settings size={16} />}
        <span>{triggerLabel}</span>
      </button>

      {open ? createPortal(
        <div className="drawer-layer" role="presentation">
          <button className="drawer-scrim" aria-label="关闭 AI 设置" onClick={requestClose} disabled={Boolean(busy)} />
          <section ref={dialogRef} tabIndex={-1} className="provider-settings-dialog" role="dialog" aria-modal="true" aria-labelledby="provider-settings-title">
            <header className="drawer-header">
              <h2 id="provider-settings-title">AI 设置</h2>
              <button className="icon-button" type="button" onClick={requestClose} disabled={Boolean(busy)} aria-label="关闭 AI 设置" title="关闭">
                <X size={18} />
              </button>
            </header>

            <div className="provider-settings-body">
              <section className={`provider-connection provider-connection--${connectionState}`} aria-label="AI 连接状态">
                <span className="provider-connection-icon" aria-hidden="true">
                  {connectionState === "testing"
                    ? <LoaderCircle className="spin" size={18} />
                    : connectionState === "connected"
                      ? <CheckCircle2 size={18} />
                      : connectionState === "failed"
                        ? <AlertTriangle size={18} />
                        : <Settings size={18} />}
                </span>
                <div>
                  <strong>{connectionLabel}</strong>
                  <span>
                    {config.configured
                      ? `${config.model ?? model}${dirty ? " · 配置有修改" : ""}`
                      : dirty ? "配置有修改，尚未保存" : "未配置，不影响本地转写"}
                  </span>
                </div>
                {config.configured && phase !== "unavailable" ? (
                  <button className="secondary-button provider-edit-connection" type="button"
                    aria-expanded={showConnectionForm} aria-controls={showConnectionForm ? "provider-config-panel" : undefined}
                    disabled={Boolean(busy) || dirty} onClick={() => setEditingConnection(!editingConnection)}>
                    {showConnectionForm ? "收起连接设置" : "编辑连接"}
                  </button>
                ) : null}
              </section>

              <div className="provider-boundary-strip" aria-label="本地与远程能力分工">
                <div className="provider-boundary-card">
                  <strong>本地语音识别（免费）</strong>
                  <span>录音与实时转文字在本机运行，不依赖 API Key。</span>
                </div>
                <div className="provider-boundary-card">
                  <strong>远程文本 AI（可选）</strong>
                  <span>用于纪要、问答与校对；支持 DeepSeek 与 OpenAI 中转。</span>
                </div>
              </div>

              <section className="provider-features" aria-label="AI 功能开关">
                <AiFeatureSwitch endpoint="/settings/llm-correction" label="大模型校对" description="用 AI 校对转写文字" onChange={refreshFeatureStatus} />
                <AiFeatureSwitch endpoint="/settings/pi-coach" label="Pi 教练" description="会中主动给建议，关闭后仍可手动问答" onChange={refreshFeatureStatus}>
                  <button type="button" className="secondary-button compact-button" disabled={Boolean(busy) || dirty || !config.configured}
                    onClick={() => void probe("pi_tool_call")}>{busy === "piProbe" ? "正在测试 Pi…" : "测试 Pi 工具调用"}</button>
                </AiFeatureSwitch>
              </section>

              {phase === "unavailable" ? (
                <div className="provider-desktop-only" role="status">
                  <Settings size={20} />
                  <p>请在桌面客户端中配置 AI。</p>
                </div>
              ) : showConnectionForm ? (
                <form className="provider-settings-form" id="provider-config-panel" onSubmit={(event) => void save(event)}>
                  <div className="provider-form-heading">
                    <strong>连接服务</strong>
                  </div>
                  <label>
                    <span>服务地址（Base URL）</span>
                    <input
                      type="url"
                      value={baseUrl}
                      onChange={(event) => {
                        if (apiKey && !sameServiceOrigin(baseUrl, event.target.value)) setApiKey("");
                        setBaseUrl(event.target.value);
                        markConfigChanged();
                      }}
                      placeholder={BASE_URL_PLACEHOLDER}
                      autoComplete="url"
                      required
                      disabled={Boolean(busy)}
                    />
                  </label>
                  <label>
                    <span>模型</span>
                    <input
                      aria-label="模型"
                      value={model}
                      onChange={(event) => {
                        setModel(event.target.value);
                        markConfigChanged();
                      }}
                      placeholder={DEFAULT_MODEL}
                      autoComplete="off"
                      required
                      disabled={Boolean(busy)}
                    />
                  </label>

                  <label>
                    <span>API Key</span>
                    <input
                      type="password"
                      value={apiKey}
                      onChange={(event) => {
                        setApiKey(event.target.value);
                        markConfigChanged();
                      }}
                      placeholder={canReuseKey ? "留空以继续使用已保存密钥" : changedService ? "输入新服务的 API Key" : "输入 API Key"}
                      autoComplete="new-password"
                      required={!canReuseKey}
                      disabled={Boolean(busy)}
                    />
                  </label>
                  <div className="credential-status">
                    {canReuseKey ? <Check size={15} /> : <KeyRound size={15} />}
                    <span>{canReuseKey ? "API Key 已安全保存" : changedService ? "更换服务后，请输入新服务的 API Key" : "API Key 尚未保存"}</span>
                  </div>

                  <details className="provider-advanced">
                    <summary>高级设置</summary>
                    <div className="provider-advanced-fields">
                      <label>
                        <span>接口协议</span>
                        <select
                          value={apiStyle}
                          onChange={(event) => {
                            setApiStyle(event.target.value as ProviderApiStyle);
                            markConfigChanged();
                          }}
                          disabled={Boolean(busy)}
                        >
                          <option value="chat_completions">Chat Completions</option>
                          <option value="responses">Responses</option>
                        </select>
                      </label>
                      <label>
                        <span>实时模型（可选）</span>
                        <input
                          value={realtimeModel}
                          onChange={(event) => {
                            setRealtimeModel(event.target.value);
                            markConfigChanged();
                          }}
                          placeholder="留空则使用上方模型"
                          autoComplete="off"
                          disabled={Boolean(busy)}
                        />
                      </label>
                      <label>
                        <span>转写校正模型（可选）</span>
                        <input
                          value={correctionModel}
                          onChange={(event) => {
                            setCorrectionModel(event.target.value);
                            markConfigChanged();
                          }}
                          placeholder="留空则使用上方模型"
                          autoComplete="off"
                          disabled={Boolean(busy)}
                        />
                      </label>
                    </div>
                    {config.realtime_model_warning === "realtime_model_inherits_general_model"
                      && !realtimeModel.trim() ? (
                        <p className="inline-warning" role="status">
                          实时教练当前继承通用模型 {config.model ?? model}。建议单独配置已通过延迟门禁的实时模型。
                        </p>
                    ) : null}
                    {config.correction_model_warning === "correction_model_inherits_general_model"
                      && !correctionModel.trim() ? (
                      <p className="inline-warning" role="status">
                        转写校正当前继承通用模型 {config.model ?? model}。可单独配置更快或更稳定的校正模型。
                      </p>
                    ) : null}
                  </details>

                  <p className="provider-settings-note">AI 功能使用会议文字。录音保存在本机。</p>
                </form>
              ) : null}
              {error ? <p className="inline-error provider-feedback" role="alert">{error}</p> : null}
              {message ? <p className="inline-success provider-feedback" role="status">{message}</p> : null}
              <details className="provider-advanced provider-diagnostics" onToggle={(event) => setDiagnosticsOpen(event.currentTarget.open)}>
                <summary>诊断与用量</summary>
                {diagnosticsOpen ? <div className="provider-advanced-fields">
                  {realtimeReadinessLabel ? (
                    <span className={providerStatus.realtime_ready === true ? "provider-realtime-ready" : "provider-realtime-warning"} role="status">
                      {realtimeReadinessLabel}
                    </span>
                  ) : null}
                  {providerStatus.provider_lanes ? (
                    <section className="provider-lane-status" aria-label="AI 功能通道状态">
                      <strong>各功能当前状态</strong>
                      <p className="provider-settings-note">连接测试验证通用模型的文字响应。开启 Pi 后可单独测试实时模型的工具调用。</p>
                      <dl>
                        {Object.entries(laneNames).map(([name, label]) => {
                          const lane = providerStatus.provider_lanes?.[name as keyof typeof laneNames];
                          return <div key={name}>
                            <dt>{label}</dt>
                            <dd>{lane ? <>
                              <strong>{laneLabel(lane)}</strong>{lane.model ? ` · ${lane.model}` : ""}
                              {lane.active_count !== null && lane.active_count > 0 ? ` · ${lane.admission_group === "realtime" ? "实时共享通道" : "当前通道"}处理中 ${lane.active_count}` : ""}
                              {lane.pending_count !== null && lane.pending_count > 0 ? ` · 等待 ${lane.pending_count}` : ""}
                              {lane.last_result ? <p className="provider-settings-note">本次运行最近请求：{resultLabels[lane.last_result.outcome] ?? "结果未知"}；不代表当前配置已验证</p> : null}
                            </> : "状态未知"}</dd>
                          </div>;
                        })}
                      </dl>
                    </section>
                  ) : null}
                  {hasUsageData(costStats) ? (
                    <div className="provider-usage-summary" aria-label="AI 用量">
                      <strong>用量</strong>
                      {periodTokenCount(costStats, "currentSession") !== null || typeof costStats?.currentSession === "number"
                        ? <span>{costDisplay(costStats, "currentSession", "本次")}</span>
                        : null}
                      {periodTokenCount(costStats, "today") !== null || typeof costStats?.today === "number"
                        ? <span>{costDisplay(costStats, "today", "今日")}</span>
                        : null}
                      {monthlyTokenCount(costStats) ? <span>本月 {formatTokenCount(monthlyTokenCount(costStats) ?? 0)} token</span> : null}
                    </div>
                  ) : null}
                  {config.configured ? (
                    <button className="danger-text-button" type="button" onClick={() => setConfirmingClear(true)} disabled={Boolean(busy) || confirmingClear}>
                      <Trash2 size={15} />移除配置
                    </button>
                  ) : null}
                </div> : null}
              </details>
            </div>

            {phase !== "unavailable" ? (
              <footer className="provider-settings-actions">
                {confirmingClose ? (
                  <div className="provider-close-confirm" role="alert">
                    <span>当前配置尚未保存，确定关闭吗？</span>
                    <button type="button" onClick={() => setConfirmingClose(false)}>继续编辑</button>
                    <button className="is-danger" type="button" onClick={discardChangesAndClose}>放弃修改</button>
                  </div>
                ) : null}
                {confirmingClear ? (
                  <div className="provider-clear-confirm" role="alert">
                    <span>确定移除已保存的 AI 配置？</span>
                    <button type="button" onClick={() => setConfirmingClear(false)} disabled={Boolean(busy)}>取消</button>
                    <button className="is-danger" type="button" onClick={() => void clear()} disabled={Boolean(busy)}>
                      {busy === "clear" ? <LoaderCircle className="spin" size={14} /> : null}
                      确认移除
                    </button>
                  </div>
                ) : null}
                <div className="provider-settings-action-row">
                  <div className="provider-settings-primary-actions">
                    <button
                      className={`secondary-button provider-test-button provider-test-button--${connectionState}`}
                      type="button"
                      onClick={() => void probe()}
                      disabled={Boolean(busy) || dirty || !config.configured}
                      title={dirty ? "请先保存修改，再测试连接" : undefined}
                    >
                      {busy === "probe" ? <LoaderCircle className="spin" size={15} /> : null}
                      {busy === "probe" ? "测试中" : "测试连接"}
                    </button>
                    {showConnectionForm ? <button className="primary-button" type="submit" form="provider-config-panel" disabled={Boolean(busy) || missingRequiredKey}>
                      {busy === "save" ? <LoaderCircle className="spin" size={15} /> : null}
                      {busy === "save" ? "正在保存" : "保存配置"}
                    </button> : null}
                  </div>
                </div>
              </footer>
            ) : null}
          </section>
        </div>,
        document.body,
      ) : null}
    </>
  );
}
