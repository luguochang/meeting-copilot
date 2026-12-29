import { RefreshCw } from "lucide-react";
import { MarkdownDocumentEditor } from "../MarkdownDocumentEditor";
import {
  approachCardLabel,
  needsSource,
  emptyReviewProductText,
  canRequestReviewProduct,
  retainedProductNotice,
  lateArrivalNotice,
} from "../reviewJobs";
import type { ReviewModel } from "../useReviewModel";

type MinutesProps = Pick<ReviewModel, "props" | "editors" | "history" | "status" | "navigation">;

function MinutesDocument({ props, editors, history, status }: MinutesProps) {
  const { state, onRetryReviewJob, onRegenerateDocument } = props;
  const { setMinutesSaveState, saveDocument, reviewBasedOnOldTranscript, transcriptEditor } = editors;
  const { loadDocumentRevisions } = history;
  const { minutesQuality, minutesCorrectionDegraded, expiredBeforeSetup, minutesJob, qualityPaused,
    hasAnyTranscript, audioProgress, retryingJobs, retryReviewJob } = status;
  const regenerateDocument = onRegenerateDocument ?? (async () => {
    throw new Error("当前页面未连接文档重生成接口");
  });
  return (
    <section className="review-document" aria-labelledby="minutes-heading">
      <MarkdownDocumentEditor
        onDraftStateChange={setMinutesSaveState}
        meetingId={state.meetingId}
        document={state.documents?.minutes}
        fallbackMarkdown={state.minutes?.markdown ?? ""}
        generationQuality={minutesQuality}
        correctionDegraded={minutesCorrectionDegraded}
        taskNotice={expiredBeforeSetup.minutes ? null : retainedProductNotice(minutesJob)}
        lateArrivalNotice={lateArrivalNotice(minutesJob, state.minutes?.jobId, state.minutes?.updatedAtMs)}
        onSave={(revision, content) => saveDocument("minutes", revision, content)}
        onLoadRevisions={() => loadDocumentRevisions("minutes")}
        onRegenerate={() => regenerateDocument("minutes")}
        generationBlockedReason={needsSource(minutesJob) ? "请先核对会议文字" : !state.minutes && !state.documents?.minutes
          ? qualityPaused ? "识别语义质量不足，正式会议纪要已暂停。"
            : !hasAnyTranscript ? "尚无可确认的会议文字，暂不能生成会议纪要。" : undefined
          : undefined}
      />
      {reviewBasedOnOldTranscript && !needsSource(minutesJob) ? (
        <div className="inline-warning stale-review-warning">
          <span>{transcriptEditor.isUserFinal ? "完整文字已由用户修改，当前复盘基于旧版本。" : "会议文字已更新，当前复盘可能基于旧版本，请重新生成后核对。"}</span>
          <button className="secondary-button compact-button" type="button" onClick={() => void regenerateDocument("minutes")}>
            <RefreshCw size={13} />基于最新文字重新整理
          </button>
        </div>
      ) : null}
      {!state.minutes && !state.documents?.minutes && qualityPaused ? (
        <p className="inline-warning">识别语义质量不足，正式会议纪要已暂停。可在会议文字中核对原文。</p>
      ) : !state.minutes && !state.documents?.minutes && !hasAnyTranscript ? (
        <p className="inline-warning">{audioProgress.tone === "success"
          ? "本次没有形成可确认的会议文字，录音已保存；补充有效音频后可重新整理。"
          : "本次没有形成可确认的会议文字，补充有效音频后可重新整理。"}</p>
      ) : !state.minutes && !state.documents?.minutes ? (
        <div className="review-empty">
          <p>{expiredBeforeSetup.minutes ? "纪要任务已过期。配置 AI 后可手动生成会议纪要。" : emptyReviewProductText("minutes", minutesJob)}</p>
          {hasAnyTranscript && onRetryReviewJob && !expiredBeforeSetup.minutes && canRequestReviewProduct(minutesJob) ? <button type="button" className="secondary-button compact-button" disabled={retryingJobs.minutes} onClick={() => void retryReviewJob("minutes")}>
            {retryingJobs.minutes ? "正在提交纪要任务…" : minutesJob ? "手动重新生成会议纪要" : "生成会议纪要"}
          </button> : null}
        </div>
      ) : null}
    </section>
  );
}

function ApproachCards({ props, status, navigation }: MinutesProps) {
  const { state, onRetryReviewJob } = props;
  const { expiredBeforeSetup, qualityPaused, hasAnyTranscript, retryingJobs, retryReviewJob } = status;
  const { showEvidence } = navigation;
  return (
    <aside className="review-considerations" aria-labelledby="considerations-heading">
      <div className="review-section-heading">
        <div>
          <span className="section-kicker">AI 补充视角</span>
          <h2 id="considerations-heading">分析建议</h2>
        </div>
      </div>
      {state.approach.cards.length > 0 && !expiredBeforeSetup.approach && retainedProductNotice(state.reviewJobs.approach) ? (
        <p className="inline-warning" role="status">{retainedProductNotice(state.reviewJobs.approach)}</p>
      ) : null}
      {state.approach.cards.length > 0 && lateArrivalNotice(state.reviewJobs.approach, state.approach.jobId, state.approach.updatedAtMs) ? (
        <p className="inline-warning" role="status">{lateArrivalNotice(state.reviewJobs.approach, state.approach.jobId, state.approach.updatedAtMs)}</p>
      ) : null}
      {state.approach.cards.length ? (
        <div className="consideration-list">
          {state.approach.cards.map((card, index) => (
            <article className="consideration-item" key={card.cardId ?? `${card.cardType}-${index}`}>
              <span className="state-label">{approachCardLabel(card.cardType)}</span>
              <p>{card.suggestionText}</p>
              {card.triggerReason ? <span>{card.triggerReason}</span> : null}
              {card.evidenceSegmentIds[0] ? (
                <button type="button" onClick={() => showEvidence(card.evidenceSegmentIds[0])}>
                  查看原话
                </button>
              ) : null}
            </article>
          ))}
        </div>
      ) : qualityPaused ? (
        <p className="inline-warning">识别语义质量不足，分析建议生成已暂停。</p>
      ) : !hasAnyTranscript ? (
        <p className="inline-warning">本次没有形成可确认的会议文字，暂时没有可生成的分析建议。</p>
      ) : (
        <div className="review-empty">
          <p>{expiredBeforeSetup.approach ? "分析任务已过期。配置 AI 后可手动生成分析建议。" : state.reviewJobs.approach?.status === "succeeded" && state.approach.updatedAtMs !== null ? "本次没有生成补充分析建议。" : emptyReviewProductText("approach", state.reviewJobs.approach)}</p>
          {hasAnyTranscript && onRetryReviewJob && !expiredBeforeSetup.approach && canRequestReviewProduct(state.reviewJobs.approach) ? <button type="button" className="secondary-button compact-button" disabled={retryingJobs.approach} onClick={() => void retryReviewJob("approach")}>
            {retryingJobs.approach ? "正在提交分析任务…" : state.reviewJobs.approach ? "重新生成分析建议" : "生成分析建议"}
          </button> : null}
        </div>
      )}
    </aside>
  );
}

export function ReviewMinutesTab(model: MinutesProps) {
  return (
    <div className="review-summary-layout">
      <MinutesDocument {...model} />
      <ApproachCards {...model} />
    </div>
  );
}
