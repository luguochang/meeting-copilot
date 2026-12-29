import { type FormEvent, useCallback, useEffect, useState } from "react";
import { fetchProviderStatus } from "../../api/client";
import { reconcileProviderStatus, type ProviderStatus } from "../../api/schema";
import { resolveTauriInvoke } from "../../desktop/tauri";
import { useModalDialog } from "../../components/useModalDialog";
import {
  connectionDraft, emptyProviderStatus, emptyResponse, phaseFor,
  readProviderConfig, requestJson, requestProbe, requestWebProviderConfig, responseError,
  sameServiceOrigin, saveProviderConfig,
  type ConnectionDraft, type CostStatsResponse, type ProviderConfigResponse, type ProviderPhase,
} from "./providerSettingsApi";

function usePanelState() {
  const [open, setOpen] = useState(false);
  const [phase, setPhase] = useState<ProviderPhase>("loading");
  const [config, setConfig] = useState<ProviderConfigResponse>(emptyResponse);
  const [providerStatus, setProviderStatus] = useState<ProviderStatus>(emptyProviderStatus);
  const [draft, setDraft] = useState(() => connectionDraft(emptyResponse));
  const [busy, setBusy] = useState<"save" | "probe" | "clear" | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [costStats, setCostStats] = useState<CostStatsResponse | null>(null);
  const [confirmingClear, setConfirmingClear] = useState(false);
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const [editingConnection, setEditingConnection] = useState(false);
  const [confirmingClose, setConfirmingClose] = useState(false);
  const [dirty, setDirty] = useState(false);
  const showConnectionForm = phase !== "unavailable" && (!config.configured || editingConnection);
  const canReuseKey = config.api_key_present && sameServiceOrigin(config.base_url, draft.baseUrl);
  const changedService = config.api_key_present && !canReuseKey;
  const missingRequiredKey = !canReuseKey && !draft.apiKey.trim();

  const requestClose = useCallback(() => {
    if (busy) return;
    if (dirty) {
      setConfirmingClose(true);
      return;
    }
    setOpen(false);
  }, [busy, dirty]);
  const dialogRef = useModalDialog(open, requestClose, Boolean(busy));
  const applyConfig = useCallback((response: ProviderConfigResponse, status: ProviderStatus) => {
    setConfig(response);
    setProviderStatus(status);
    setPhase(phaseFor(response, status));
    setDraft(connectionDraft(response));
    setDirty(false);
  }, []);

  return {
    open, setOpen, phase, setPhase, config, setConfig, providerStatus, setProviderStatus, draft, setDraft,
    busy, setBusy, message, setMessage, error, setError, costStats, setCostStats, confirmingClear,
    setConfirmingClear, diagnosticsOpen, setDiagnosticsOpen, editingConnection, setEditingConnection,
    confirmingClose, setConfirmingClose, dirty, setDirty, showConnectionForm, canReuseKey, changedService,
    missingRequiredKey, requestClose, dialogRef, applyConfig,
  };
}

type PanelState = ReturnType<typeof usePanelState>;

function usePanelData(state: PanelState) {
  const { open, applyConfig, setError, setPhase, setCostStats } = state;
  const refresh = useCallback(async () => {
    try {
      const [response, runtimeStatus] = await Promise.all([
        readProviderConfig(), fetchProviderStatus().catch(() => null),
      ]);
      applyConfig(response, reconcileProviderStatus(response, runtimeStatus));
      setError(response.command_status === "ok" ? null : response.errors.join("；"));
    } catch (statusError) {
      setPhase("error");
      setError(statusError instanceof Error ? statusError.message : "AI 配置状态读取失败");
    }
  }, [applyConfig, setError, setPhase]);

  useEffect(() => { void refresh(); }, [refresh]);

  const loadUsage = useCallback(async () => {
    try {
      setCostStats(await requestJson<CostStatsResponse>("/settings/cost-stats"));
    } catch {
      setCostStats(null);
    }
  }, [setCostStats]);

  useEffect(() => {
    if (open) void loadUsage();
  }, [loadUsage, open]);

  return { refresh, loadUsage };
}

function editDraft(state: PanelState, change: Partial<ConnectionDraft>) {
  const { setDirty, setConfirmingClose, setMessage, setError, setProviderStatus } = state;
  state.setDraft((current) => {
    if (change.baseUrl !== undefined && !sameServiceOrigin(current.baseUrl, change.baseUrl)) {
      // The hidden overrides and protocol belong to the previous endpoint.
      // Compare consecutive addresses so deliberate edits on the new origin stick.
      return {
        ...current, baseUrl: change.baseUrl, apiKey: "", realtimeModel: "",
        correctionModel: "", apiStyle: "chat_completions",
      };
    }
    return { ...current, ...change };
  });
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
}

async function testConnection(state: PanelState, loadUsage: () => Promise<void>) {
  const { busy, config, setBusy, setError, setMessage, providerStatus, setProviderStatus, setConfig, setPhase } = state;
  if (busy || !config.configured) return;
  setBusy("probe");
  setError(null);
  setMessage(null);
  try {
    if (!providerStatus.runtime_synced) {
      const synced = await readProviderConfig(true);
      if (synced.command_status !== "ok" || !synced.runtime_synced) {
        throw responseError(synced, "AI 配置连接失败");
      }
      setConfig(synced);
      const probeBaseStatus = reconcileProviderStatus(synced, null);
      setProviderStatus(probeBaseStatus);
      setPhase(phaseFor(synced, probeBaseStatus));
    }
    const body = await requestProbe();
    const verified = body?.ok === true && body.operational === true && body.probe_kind === "text";
    setProviderStatus((current) => ({ ...current, text_probe_status: verified ? "succeeded" : "not_run" }));
    if (!verified) setMessage("服务尚未返回文字连接测试结果。");
    setPhase("configured");
    await loadUsage();
  } catch (probeError) {
    setProviderStatus((current) => ({ ...current, text_probe_status: "failed" }));
    setError(probeError instanceof Error ? probeError.message : "连接测试失败");
  } finally {
    setBusy(null);
  }
}

async function removeConnection(state: PanelState, onFeatureChanged?: () => void) {
  const { busy, setBusy, setError, setMessage, applyConfig, setConfirmingClear, setConfirmingClose } = state;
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
    const status = response.configured
      ? reconcileProviderStatus(response, await fetchProviderStatus().catch(() => null))
      : emptyProviderStatus;
    applyConfig(response, status);
    setMessage(response.configured ? "网页配置已移除" : "AI 配置已移除");
    onFeatureChanged?.();
    setConfirmingClear(false);
    setConfirmingClose(false);
  } catch (clearError) {
    setError(clearError instanceof Error ? clearError.message : "AI 配置移除失败");
  } finally {
    setBusy(null);
  }
}

export function useProviderSettings(onFeatureChanged?: () => void) {
  const state = usePanelState();
  const { refresh, loadUsage } = usePanelData(state);
  const { setOpen, setDirty, setConfirmingClose, setConfirmingClear, setProviderStatus,
    setPhase, setBusy, setError, setMessage, setEditingConnection } = state;
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (state.busy || state.missingRequiredKey) return;
    setBusy("save");
    setError(null);
    setMessage(null);
    try {
      const synced = await saveProviderConfig(state.draft);
      // Never carry old lane models, circuit or verification results to the new identity.
      const status = reconcileProviderStatus(synced, null);
      state.applyConfig(synced, { ...status, probe_status: "not_run", text_probe_status: "not_run" });
      setEditingConnection(true);
      setMessage("AI 配置已保存，可测试通用模型的文字响应。");
      onFeatureChanged?.();
      setConfirmingClear(false);
      setConfirmingClose(false);
      const [runtime] = await Promise.all([fetchProviderStatus().catch(() => null), loadUsage()]);
      const fresh = reconcileProviderStatus(synced, runtime);
      if (fresh.provider_lanes) {
        setProviderStatus((current) => ({ ...current, provider_lanes: fresh.provider_lanes }));
      }
    } catch (saveError) {
      setPhase("error");
      setError(saveError instanceof Error ? saveError.message : "AI 配置保存失败");
    } finally {
      setBusy(null);
    }
  };

  const refreshFeatureStatus = () => {
    void fetchProviderStatus().then(setProviderStatus).catch(() => undefined);
    onFeatureChanged?.();
  };
  const discardChangesAndClose = () => {
    setOpen(false);
    setDirty(false);
    setConfirmingClose(false);
    setConfirmingClear(false);
    void refresh();
  };
  return {
    ...state, save, discardChangesAndClose, refreshFeatureStatus,
    change: (update: Partial<ConnectionDraft>) => editDraft(state, update),
    probe: () => testConnection(state, loadUsage),
    clear: () => removeConnection(state, onFeatureChanged),
  };
}

export type ProviderPanel = ReturnType<typeof useProviderSettings>;
