import { Trash2 } from "lucide-react";
import type { ProviderLaneStatus } from "../../api/schema";
import type { CostStatsResponse, ProviderConnectionState } from "./providerSettingsApi";
import type { ProviderPanel } from "./useProviderSettings";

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

function formatTokenCount(value: number): string {
  return new Intl.NumberFormat("zh-CN").format(value);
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

function piStatus(panel: ProviderPanel) {
  const { providerStatus, phase, config, busy } = panel;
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
  return realtimeReadinessLabel;
}

function ProviderLanes({ panel }: { panel: ProviderPanel }) {
  const { providerStatus } = panel;
  if (!providerStatus.provider_lanes && panel.showExperimentalPi) return null;
  const missingStatus = panel.phase === "unconfigured" ? "未配置" : "状态未知";
  return (
    <section className="provider-lane-status" aria-label="AI 功能通道状态">
      <strong>各功能当前状态</strong>
      <p className="provider-settings-note">连接测试验证通用模型的文字响应。{panel.showExperimentalPi && "开启 Pi 后可单独测试实时模型的工具调用。"}</p>
      <dl>
        {Object.entries(laneNames).map(([name, label]) => {
          if (!panel.showExperimentalPi && (name === "pi_realtime" || name === "pi_deep")) return null;
          const lane = providerStatus.provider_lanes?.[name as keyof typeof laneNames];
          return <div key={name}>
            <dt>{label}</dt>
            <dd>{lane ? <>
              <strong>{laneLabel(lane)}</strong>{lane.model ? ` · ${lane.model}` : ""}
              {lane.active_count !== null && lane.active_count > 0 ? ` · ${lane.admission_group === "realtime" ? "实时共享通道" : "当前通道"}处理中 ${lane.active_count}` : ""}
              {lane.pending_count !== null && lane.pending_count > 0 ? ` · 等待 ${lane.pending_count}` : ""}
              {lane.last_result ? <p className="provider-settings-note">本次运行最近请求：{resultLabels[lane.last_result.outcome] ?? "结果未知"}；不代表当前配置已验证</p> : null}
            </> : missingStatus}</dd>
          </div>;
        })}
      </dl>
    </section>
  );
}

export function ProviderDiagnostics({ panel }: { panel: ProviderPanel }) {
  const { config, busy, providerStatus, costStats, confirmingClear, setConfirmingClear,
    diagnosticsOpen, setDiagnosticsOpen } = panel;
  const realtimeReadinessLabel = panel.showExperimentalPi ? piStatus(panel) : null;
  return (
    <details className="provider-advanced provider-diagnostics" onToggle={(event) => setDiagnosticsOpen(event.currentTarget.open)}>
      <summary>诊断与用量</summary>
      {diagnosticsOpen ? <div className="provider-advanced-fields">
        {realtimeReadinessLabel ? (
          <span className={providerStatus.realtime_ready === true ? "provider-realtime-ready" : "provider-realtime-warning"} role="status">
            {realtimeReadinessLabel}
          </span>
        ) : null}
        <ProviderLanes panel={panel} />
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
        {config.configured && config.config_source !== "environment" ? (
          <button className="danger-text-button" type="button" onClick={() => setConfirmingClear(true)} disabled={Boolean(busy) || confirmingClear}>
            <Trash2 size={15} />移除配置
          </button>
        ) : null}
      </div> : null}
    </details>
  );
}
