import { Check, KeyRound, Settings } from "lucide-react";
import { DEFAULT_MODEL, type ProviderApiStyle } from "./providerSettingsApi";
import type { ProviderPanel } from "./useProviderSettings";

const BASE_URL_PLACEHOLDER = "https://api.example.com/v1";

function AdvancedModels({ panel }: { panel: ProviderPanel }) {
  const { apiStyle, realtimeModel, correctionModel, model } = panel.draft;
  const { busy, config, change } = panel;
  return (
    <details className="provider-advanced">
      <summary>高级设置</summary>
      <div className="provider-advanced-fields">
        <label>
          <span>接口协议</span>
          <select
            value={apiStyle}
            onChange={(event) => change({ apiStyle: event.target.value as ProviderApiStyle })}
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
            onChange={(event) => change({ realtimeModel: event.target.value })}
            placeholder="留空则使用上方模型"
            autoComplete="off"
            disabled={Boolean(busy)}
          />
        </label>
        <label>
          <span>转写校正模型（可选）</span>
          <input
            value={correctionModel}
            onChange={(event) => change({ correctionModel: event.target.value })}
            placeholder="留空则使用上方模型"
            autoComplete="off"
            disabled={Boolean(busy)}
          />
        </label>
      </div>
      {panel.showExperimentalPi && config.realtime_model_warning === "realtime_model_inherits_general_model"
        && !realtimeModel.trim() ? (
          <p className="inline-warning" role="status">
            实时教练当前继承通用模型 {model}。建议单独配置已通过延迟门禁的实时模型。
          </p>
      ) : null}
      {config.correction_model_warning === "correction_model_inherits_general_model"
        && !correctionModel.trim() ? (
        <p className="inline-warning" role="status">
          转写校正当前继承通用模型 {model}。可单独配置更快或更稳定的校正模型。
        </p>
      ) : null}
    </details>
  );
}

function Credentials({ panel }: { panel: ProviderPanel }) {
  const { canReuseKey, changedService, change, busy, draft: { apiKey } } = panel;
  return (
    <>
      <label>
        <span>API Key</span>
        <input
          type="password"
          value={apiKey}
          onChange={(event) => change({ apiKey: event.target.value })}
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
    </>
  );
}

export function ProviderConnectionForm({ panel }: { panel: ProviderPanel }) {
  const { showConnectionForm, phase, change, busy, save, draft: { baseUrl, model } } = panel;
  if (phase === "unavailable") {
    return (
      <div className="provider-desktop-only" role="status">
        <Settings size={20} />
        <p>请在桌面客户端中配置 AI。</p>
      </div>
    );
  }
  if (!showConnectionForm) return null;
  return (
    <form className="provider-settings-form" id="provider-config-panel" onSubmit={(event) => void save(event)}>
      <div className="provider-form-heading">
        <strong>连接服务</strong>
      </div>
      <label>
        <span>服务地址（Base URL）</span>
        <input
          type="url"
          value={baseUrl}
          onChange={(event) => change({ baseUrl: event.target.value })}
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
          onChange={(event) => change({ model: event.target.value })}
          placeholder={DEFAULT_MODEL}
          autoComplete="off"
          required
          disabled={Boolean(busy)}
        />
      </label>
      <Credentials panel={panel} />
      <AdvancedModels panel={panel} />
      <p className="provider-settings-note">AI 功能使用会议文字。录音保存在本机。</p>
    </form>
  );
}
