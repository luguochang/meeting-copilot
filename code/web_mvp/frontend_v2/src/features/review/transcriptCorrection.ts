import type { TranscriptSegment } from "../../domain/events";
import { isUncorrectedRecovery } from "../../domain/transcriptRecovery";

export interface TranscriptCorrectionSummary {
  total: number;
  changed: number;
  verified: number;
  failed: number;
  pending: number;
  failureReason: string | null;
  state: "corrected" | "processing" | "failed" | "skipped" | "raw";
}

const transcriptCorrectionFailureLabels = new Map<string, string>([
  ["correction_not_evaluated", "未取得有效校对结果"],
  ["provider_timeout", "响应超时"],
  ["TimeoutError", "响应超时"],
  ["deadline_exceeded", "响应超时"],
  ["correction_speech_mode_changed", "未通过原意校验"],
  ["correction_meeting_fact_changed", "未通过原意校验"],
  ["correction_provider_rates_not_configured", "因 Provider 未配置价格费率未执行"],
  ["correction_provider_budget_exhausted", "因本轮校对预算已用尽未执行"],
  ["correction_batch_mapping_invalid", "校对结果无法与原文段落对应"],
  ["correction_batch_marker_in_text", "校对结果含有分段标记"],
  ["correction_text_similarity_too_low", "校对结果与原文差异过大"],
  ["correction_length_ratio_out_of_bounds", "校对结果与原文差异过大"],
  ["correction_empty_text", "校对未取得有效正文"],
  ["correction_empty_semantic_text", "校对未取得有效正文"],
  ["correction_result_rejected", "校对结果未通过校验"],
  ["correction_terminology_changed_after_response", "校对期间术语发生变化"],
  ["correction_usage_record_failed", "校对用量记录失败"],
  ["correction_post_response_failed", "校对结果在本地处理时失败"],
]);

function transcriptCorrectionFailureReason(segments: TranscriptSegment[]): string | null {
  // These are final segment outcomes, not provider attempts or batch counts.
  const counts = new Map<string, number>();
  for (const segment of segments) {
    if (segment.correctionStatus !== "failed_preserved_original" || segment.correctionErrorClass === "correction_disabled_by_setting") continue;
    const reason = transcriptCorrectionFailureLabels.get(segment.correctionErrorClass ?? "") ?? "失败原因未明确";
    counts.set(reason, (counts.get(reason) ?? 0) + 1);
  }
  return counts.size ? `${[...counts].map(([reason, count]) => `${count} 段${reason}`).join("；")}。原始识别文字已保留。` : null;
}

export function summarizeTranscriptCorrection(segments: TranscriptSegment[]): TranscriptCorrectionSummary {
  const total = segments.length;
  const changed = segments.filter((segment) => segment.correctionStatus === "changed").length;
  const verified = segments.filter((segment) => ["changed", "no_change"].includes(segment.correctionStatus ?? "")).length;
  const skipped = segments.filter((segment) => segment.correctionErrorClass === "correction_disabled_by_setting").length;
  const failed = segments.filter((segment) =>
    segment.correctionStatus === "failed_preserved_original" && segment.correctionErrorClass !== "correction_disabled_by_setting",
  ).length;
  const pending = segments.filter((segment) => ["pending", "processing"].includes(segment.correctionStatus ?? "") && !isUncorrectedRecovery(segment)).length;
  return {
    total,
    changed,
    verified,
    failed,
    pending,
    failureReason: transcriptCorrectionFailureReason(segments),
    state: total > 0 && skipped === total ? "skipped"
      : total > 0 && verified === total ? "corrected"
        : pending > 0 ? "processing"
          : failed > 0 ? "failed" : "raw",
  };
}
