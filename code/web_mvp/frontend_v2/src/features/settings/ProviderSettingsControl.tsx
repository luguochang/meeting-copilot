import { AlertTriangle, CheckCircle2, LoaderCircle, Settings, X } from "lucide-react";
import { type ReactNode, type Ref, useCallback, useEffect, useId, useState } from "react";
import { createPortal } from "react-dom";
import { requestJson, type ProviderConnectionState } from "./providerSettingsApi";
import { ProviderConnectionForm } from "./ProviderConnectionForm";
import { ProviderDiagnostics } from "./ProviderDiagnostics";
import { useProviderSettings, type ProviderPanel } from "./useProviderSettings";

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

type PanelProps = { panel: ProviderPanel };

function connectionLabels(panel: ProviderPanel) {
  const { config, phase, busy, providerStatus, draft: { model } } = panel;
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
        : connectionState === "untested"
          ? config.config_source === "environment" ? "环境变量已启用，待测试" : "已保存，待测试"
          : "尚未配置";
  return { connectionState, triggerLabel, connectionLabel };
}

function ConnectionStatus({ panel }: PanelProps) {
  const { connectionLabel, connectionState } = connectionLabels(panel);
  const { config, busy, dirty, phase, draft: { model }, editingConnection,
    showConnectionForm, setEditingConnection } = panel;
  return (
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
  );
}

function ProviderActions({ panel }: PanelProps) {
  const { busy, dirty, config, message, error, confirmingClose, setConfirmingClose, confirmingClear,
    setConfirmingClear, discardChangesAndClose, clear, probe, showConnectionForm, missingRequiredKey } = panel;
  const { connectionState } = connectionLabels(panel);
  return (
    <footer className="provider-settings-actions">
      {error ? <p className="inline-error provider-feedback" role="alert">{error}</p> : null}
      {message ? <p className="inline-success provider-feedback" role="status">{message}</p> : null}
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
  );
}

function ProviderBody({ panel }: PanelProps) {
  const { busy, config, dirty, refreshFeatureStatus, probe } = panel;
  return (
    <div className="provider-settings-body">
      <ConnectionStatus panel={panel} />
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
        {panel.showExperimentalPi && (
          <AiFeatureSwitch endpoint="/settings/pi-coach" label="Pi 教练" description="会中主动给建议，关闭后仍可手动问答" onChange={refreshFeatureStatus}>
            <button type="button" className="secondary-button compact-button" disabled={Boolean(busy) || dirty || !config.configured}
              onClick={() => void probe("pi_tool_call")}>{busy === "piProbe" ? "正在测试 Pi…" : "测试 Pi 工具调用"}</button>
          </AiFeatureSwitch>
        )}
      </section>
      <ProviderConnectionForm panel={panel} />
      {config.config_source === "environment" && config.configured ? (
        <p className="provider-feedback">当前使用环境变量配置的模型：{config.model}</p>
      ) : null}
      <ProviderDiagnostics panel={panel} />
    </div>
  );
}

interface ControlProps {
  onFeatureChanged?: () => void;
  onConfigured?: (configured: boolean) => void;
  triggerRef?: Ref<HTMLButtonElement>;
}

export function ProviderSettingsControl({ onFeatureChanged, onConfigured, triggerRef }: ControlProps) {
  const panel = useProviderSettings(onFeatureChanged);
  const { open, setOpen, phase, busy, dialogRef, requestClose, setConfirmingClear,
    setConfirmingClose, setDiagnosticsOpen, setEditingConnection } = panel;
  const { triggerLabel } = connectionLabels(panel);
  useEffect(() => {
    if (phase !== "loading") onConfigured?.(panel.config.configured);
  }, [onConfigured, panel.config.configured, phase]);
  return (
    <>
      <button
        ref={triggerRef}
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
            <ProviderBody panel={panel} />
            {phase !== "unavailable" ? <ProviderActions panel={panel} /> : null}
          </section>
        </div>,
        document.body,
      ) : null}
    </>
  );
}
