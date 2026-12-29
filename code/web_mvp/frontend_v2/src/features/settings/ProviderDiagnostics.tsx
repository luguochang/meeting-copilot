import { Trash2 } from "lucide-react";
import type { ProviderLaneStatus } from "../../api/schema";
import type { CostStatsResponse } from "./providerSettingsApi";
import type { ProviderPanel } from "./useProviderSettings";

function laneLabel(lane: ProviderLaneStatus): string {
  if (!lane.configured) return "未配置";
  if (!lane.enabled) return "已关闭";
  if (lane.circuit_status === "open" || lane.circuit_status === "half_open") return "暂不可用";
  if (lane.circuit_status === "unknown") return "状态未知";
  if (lane.probe_status === "failed") return "测试失败";
  return lane.probe_status === "succeeded" ? "已就绪" : "待测试";
}

const laneNames = {
  answer: "即时回答", direct_semantic: "结构化整理", correction: "文字校对",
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

function hasDetailedUsage(stats: CostStatsResponse | null, includeToday: boolean): boolean {
  if (!stats) return false;
  return [
    stats.currentSession,
    includeToday && stats.today,
    periodTokenCount(stats, "currentSession"),
    includeToday && periodTokenCount(stats, "today"),
    monthlyTokenCount(stats),
  ].some((value) => typeof value === "number" && Number.isFinite(value) && value > 0);
}

export function TodayUsage({ panel }: { panel: ProviderPanel }) {
  const stats = panel.costStats;
  const tokens = periodTokenCount(stats, "today");
  const estimated = typeof stats?.today === "number" && Number.isFinite(stats.today)
    && (stats.costStatus === "estimated" || stats.estimated === true);
  return <div className="provider-today" aria-label="今日用量">
    <strong>今日用量</strong>
    {tokens !== null && <span>{formatTokenCount(tokens)} token</span>}
    {estimated && <span>{costDisplay(stats, "today", "")}</span>}
    {!estimated && tokens === null && <span>{stats ? "暂无记录" : "暂时无法读取"}</span>}
  </div>;
}

function ProviderLanes({ panel }: { panel: ProviderPanel }) {
  const { providerStatus } = panel;
  const missingStatus = panel.phase === "unconfigured" ? "未配置" : "状态未知";
  return (
    <section className="provider-lane-status" aria-label="AI 功能通道状态">
      <strong>各功能当前状态</strong>
      <p className="provider-settings-note">连接测试只检查主模型，未单独测试的功能会显示「待测试」。</p>
      <dl>
        {Object.entries(laneNames).map(([name, label]) => {
          const lane = providerStatus.provider_lanes?.[name as keyof typeof laneNames];
          return <div key={name}>
            <dt>{label}</dt>
            <dd>{lane ? <>
              <strong>{laneLabel(lane)}</strong>{lane.model ? ` · ${lane.model}` : ""}
              {lane.active_count !== null && lane.active_count > 0 ? ` · ${lane.admission_group === "realtime" ? "实时共享通道" : "当前通道"}处理中 ${lane.active_count}` : ""}
              {lane.pending_count !== null && lane.pending_count > 0 ? ` · 等待 ${lane.pending_count}` : ""}
              {lane.last_result ? <p className="provider-settings-note">最近一次 · {resultLabels[lane.last_result.outcome] ?? "结果未知"}（可能使用旧配置）</p> : null}
            </> : missingStatus}</dd>
          </div>;
        })}
      </dl>
    </section>
  );
}

export function ProviderDiagnostics({ panel }: { panel: ProviderPanel }) {
  const { config, busy, costStats, confirmingClear, setConfirmingClear,
    diagnosticsOpen, setDiagnosticsOpen } = panel;
  return (
    <details className="provider-advanced provider-diagnostics" onToggle={(event) => setDiagnosticsOpen(event.currentTarget.open)}>
      <summary>诊断与用量</summary>
      {diagnosticsOpen ? <div className="provider-advanced-fields">
        <ProviderLanes panel={panel} />
        {hasDetailedUsage(costStats, !config.configured) ? (
          <div className="provider-usage-summary" aria-label="AI 用量">
            <strong>用量明细</strong>
            {periodTokenCount(costStats, "currentSession") !== null || typeof costStats?.currentSession === "number"
              ? <span>{costDisplay(costStats, "currentSession", "本次")}</span>
              : null}
            {!config.configured && (periodTokenCount(costStats, "today") !== null || typeof costStats?.today === "number")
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
