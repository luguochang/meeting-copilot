import { LoaderCircle, RotateCcw } from "lucide-react";
import type { TranscriptCorrectionSummary } from "./transcriptCorrection";

interface Props {
  summary: TranscriptCorrectionSummary;
  availability: unknown;
  onEvidence?: () => void;
  onRetry?: () => Promise<void>;
  onRefresh?: () => void;
  retryHint: string | null;
  busy: boolean;
  insideTranscript: boolean;
}

export function ReviewCorrection({
  summary, availability, onEvidence, onRetry, onRefresh, retryHint, busy, insideTranscript,
}: Props) {
  if (!summary.total || summary.state === "corrected" || availability === "disabled") return null;
  const processing = summary.state === "processing";
  const waiting = processing && availability === "unconfigured";
  const serviceFailure = availability === "open" || availability === "half_open";
  const failure = summary.failed > 0;
  const canStart = insideTranscript && !failure && !processing && availability === "closed";
  // Routine progress belongs with the text. Only actual failures demand attention above the tabs.
  if (!failure && !serviceFailure && !insideTranscript) return null;
  if (!failure && !serviceFailure && !processing && !canStart) return null;
  const title = failure
    ? summary.verified > 0 ? "部分文字仍为原始 ASR" : "当前文字是原始 ASR"
    : waiting ? "AI 校对待配置"
      : serviceFailure ? "校对服务暂不可用" : processing ? "AI 正在校对会议文字" : null;
  const update = waiting ? '已保留识别文字，' + summary.pending + ' 段待校对。'
    : processing ? '已校对 ' + summary.verified + '/' + summary.total + ' 段，剩余 ' + summary.pending + ' 段处理中。'
      : failure ? '已校对 ' + summary.verified + '/' + summary.total + ' 段。' : "";
  return (
    <div className={failure ? "inline-error" : serviceFailure ? "inline-warning" : "review-correction-inline"}
      role={failure ? "alert" : "status"}>
      {title && <strong className="review-correction-title">{title}</strong>}
      {update && <span>{update}{summary.failureReason}</span>}
      {failure && onEvidence && (
        <button className="secondary-button compact-button" type="button" onClick={onEvidence}>查看未完成校对的原文</button>
      )}
      {onRetry && (failure || serviceFailure || canStart) && (
        <button className="secondary-button compact-button" type="button" onClick={() => void onRetry()}
          disabled={Boolean(retryHint) || busy || processing}
          aria-describedby={retryHint ? "correction-retry-hint" : undefined}>
          {busy ? <LoaderCircle className="spin" size={14} /> : <RotateCcw size={14} />}
          {canStart ? "校对会议文字" : "重试 AI 校对"}
        </button>
      )}
      {onRetry && retryHint && (failure || serviceFailure) && <>
        <span id="correction-retry-hint">{retryHint}</span>
        {onRefresh && <button type="button" className="secondary-button compact-button" onClick={onRefresh}>
          刷新校对状态
        </button>}
      </>}
    </div>
  );
}
