import { formatRecordingWarning } from "../live-meeting/recordingReceipt";
import type { ReviewDocumentKind, ReviewJob, ReviewJobKind } from "../../domain/events";

export const jobNames: Record<ReviewJobKind, string> = {
  minutes: "会议纪要",
  approach: "分析建议",
  index: "内容索引",
};

export const documentNames: Record<ReviewDocumentKind, string> = {
  minutes: "会议复盘",
  decisions: "决策",
  action_items: "行动项",
  risks: "风险",
  transcript: "完整文字",
};

export function approachCardLabel(cardType: string): string {
  if (cardType === "approach.alternative") return "备选方案";
  if (cardType === "approach.risk") return "风险提示";
  if (cardType === "approach.consideration") return "考虑事项";
  return "分析建议";
}

const PROVIDER_NOT_CONFIGURED_ERROR = "ProviderRuntimeNotConfiguredDeferred";

export function correctionRetryHint(data: Record<string, unknown>): string | null {
  switch (data.state) {
    case "closed": return null;
    case "disabled": return "请在右上角的 AI 设置中开启「大模型校对」，再返回本场重试。";
    case "unconfigured": return "请在右上角的 AI 设置中配置模型，再返回本场重试。";
    case "half_open": return "校对服务正在恢复，请稍后刷新校对状态。";
    case "open": return data.retry_after_ms === 0 ? null : "校对服务暂时不可用，请稍后刷新校对状态。";
    default: return "尚未取得当前校对状态，请刷新后重试。";
  }
}

export function providerNotConfigured(job: ReviewJob | undefined): boolean {
  return job?.errorClass === PROVIDER_NOT_CONFIGURED_ERROR;
}

export function integrityWarning(value: unknown) {
  if (!value || typeof value !== "object") return null;
  const { confirmed_duration_ms: duration, gaps } = value as Record<string, unknown>;
  const ranges = Array.isArray(gaps) ? gaps.flatMap((gap) =>
    typeof gap?.start_ms === "number"
      ? [{ startMs: gap.start_ms, endMs: typeof gap.end_ms === "number" ? gap.end_ms : null }]
      : []) : [];
  return formatRecordingWarning(typeof duration === "number" ? duration : null, ranges);
}

export function needsSource(job?: ReviewJob) {
  return job?.errorClass === "post_meeting_source_ineligible" && job.retryable !== true;
}

export function jobState(job: ReviewJob | undefined, qualityPaused: boolean): { text: string; tone: string } {
  if (!job) return { text: "未安排", tone: "muted" };
  if (needsSource(job)) return { text: "原文不足，需核对", tone: "warning" };
  if (job.status === "succeeded") {
    return job.output?.degraded === true
      ? { text: "部分完成", tone: "warning" }
      : { text: "已完成", tone: "success" };
  }
  if (job.status === "failed" || job.status === "cancelled") {
    if (qualityPaused && (job.kind === "minutes" || job.kind === "approach")) {
      return { text: "识别质量不足，已暂停", tone: "warning" };
    }
    if (job.errorClass === "deadline_exceeded" || job.errorClass === "provider_timeout") return { text: "生成超时", tone: "error" };
    return job.status === "cancelled" ? { text: "已取消", tone: "muted" } : { text: "生成失败", tone: "error" };
  }
  if (job.status === "retry_wait") {
    return providerNotConfigured(job)
      ? { text: "等待配置 AI", tone: "warning" }
      : { text: "等待重试", tone: "working" };
  }
  if (job.status === "running") return { text: "正在生成", tone: "working" };
  if (job.status === "unknown") return { text: "状态未知", tone: "warning" };
  return { text: "等待处理", tone: "working" };
}

export function emptyReviewProductText(kind: "minutes" | "approach", job: ReviewJob | undefined): string {
  if (needsSource(job)) return "原文不足，请先核对会议文字或从保存录音补识别。";
  const name = jobNames[kind];
  if (!job) return `${name}尚未开始生成，可按需手动生成。`;
  if (job.status === "retry_wait" && providerNotConfigured(job)) return `${name}尚未生成。`;
  if (job.status === "running") return kind === "minutes" ? "会议纪要正在生成，完成后会自动出现在这里。" : "分析建议正在整理。";
  if (job.status === "pending") return `${name}已排队，等待处理。`;
  if (job.status === "retry_wait") return `${name}等待重试，尚未生成。`;
  if (job.status === "failed" || job.status === "cancelled") {
    if (job.errorClass === "deadline_exceeded" || job.errorClass === "provider_timeout") return `${name}生成超时。可在本场会议重新生成。`;
    if (job.errorClass === "post_meeting_provider_auth_invalid") return `${name}生成失败。请在 AI 设置中检查服务地址和密钥，然后重新生成。`;
    if (job.errorClass === "provider_429") return `${name}生成失败。AI 服务当前限流，请稍后重新生成。`;
    if (job.errorClass === "post_meeting_provider_unavailable" || job.errorClass === "provider_transport") return `${name}生成失败。请在 AI 服务恢复连接后重新生成。`;
  }
  if (job.status === "cancelled") return `${name}任务已取消，不会自动继续；可按需手动重新生成。`;
  if (job.status === "failed") return `${name}生成失败，可按需重试；会议文字仍保留。`;
  if (job.status === "succeeded") return `${name}任务已结束，但没有可显示的结果；请刷新状态后核对，或手动重新生成。`;
  return `${name}任务状态暂不可用，请先刷新状态。`;
}

export function canRequestReviewProduct(job: ReviewJob | undefined) {
  if (needsSource(job)) return false;
  return !job || ["failed", "cancelled", "succeeded"].includes(job.status);
}

export function reviewJobError(job: ReviewJob): string {
  if (needsSource(job)) return "原文不足，请先核对会议文字。";
  if (job.errorMessage) return job.errorMessage;
  if (job.status === "cancelled") return "任务已取消，不会自动继续。会议文字仍保留，可按需手动重新生成。";
  const error = (job.errorClass ?? "").toLocaleLowerCase();
  if (error === PROVIDER_NOT_CONFIGURED_ERROR.toLocaleLowerCase()) {
    return "AI 尚未配置。配置 AI 后可继续生成。";
  }
  if (/auth|credential|api.?key/.test(error)) return "Provider 未连接，请检查 AI 设置后重试。";
  if (/timeout/.test(error)) return "Provider 响应超时，可以单独重试此产物。";
  if (/rate|limit|429/.test(error)) return "Provider 请求受限，请稍后重试此产物。";
  if (/schema|validation|json/.test(error)) return "AI 返回结构不完整，可以重新生成此产物。";
  if (/local|service|connection/.test(error)) return "本地会议服务暂不可用，请恢复后重试。";
  return "此产物生成失败，文字、录音和其他会议结果不受影响。";
}

export function matchingArtifactOutput(job: ReviewJob | undefined, artifactJobId: string | null | undefined) {
  return artifactJobId && artifactJobId === job?.id ? job.output : null;
}

export function retainedProductNotice(job: ReviewJob | undefined): string | null {
  if (!job || (job.status === "retry_wait" && providerNotConfigured(job))) return null;
  if (["failed", "cancelled"].includes(job.status)) return "本轮未完成，已保留内容请核对。";
  if (["pending", "running", "retry_wait"].includes(job.status)) return "本轮正在处理，当前展示已保留内容。";
  if (job.status === "unknown") return "本轮任务状态需核对，当前展示已保留内容。";
  return null;
}

export function lateArrivalNotice(job: ReviewJob | undefined, artifactJobId: string | null | undefined,
  artifactUpdatedAtMs: number | null | undefined): string | null {
  return job?.status === "cancelled" && job.errorClass === "deadline_exceeded"
    && Boolean(artifactJobId) && artifactJobId === job.id
    && typeof job.completedAtMs === "number" && job.completedAtMs > 0
    && typeof artifactUpdatedAtMs === "number" && artifactUpdatedAtMs > job.completedAtMs
    ? "本轮产物在超时后到达，请核对后使用。" : null;
}
