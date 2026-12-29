import { AlertCircle } from "lucide-react";
import { TranscriptRecoveryStatus } from "../live-meeting/TranscriptRecoveryStatus";
import { RecoveryPanel } from "./RecoveryPanel";
import { ReviewProgress } from "./ReviewProgress";
import { ReviewCorrection } from "./ReviewCorrection";
import { jobNames, providerNotConfigured, reviewJobError } from "./reviewJobs";
import type { ReviewModel } from "./useReviewModel";

function GenerationStatus({ status, navigation }: Pick<ReviewModel, "status" | "navigation">) {
  const { setActiveTab } = navigation;
  const { reviewCompletionPercent, textProgressLabel, savedHumanTranscript, hasAnyTranscript, audioProgress, retryReviewJob,
    reviewJobEntries, expiredBeforeSetup, retryingJobs, recordingGap, audioSavedOnly, sourceBlocked, failedReviewJobNames } = status;
  return (
    <>
      <ReviewProgress completed={reviewCompletionPercent} text={textProgressLabel} saved={savedHumanTranscript}
        hasText={hasAnyTranscript} audio={audioProgress} onRetry={retryReviewJob}
        steps={reviewJobEntries.map(({ kind, job, state: status, blockedByQuality }) => {
          const failed = job && !expiredBeforeSetup[kind] && ["failed", "cancelled"].includes(job.status);
          return {
            kind, label: jobNames[kind] + "：" + status.text, tone: status.tone,
            hint: job && !expiredBeforeSetup[kind] && (failed || providerNotConfigured(job)) ? reviewJobError(job) : undefined,
            retryLabel: failed && !blockedByQuality ? "重试" + jobNames[kind] + "任务" : undefined,
            retrying: retryingJobs[kind],
          };
        })} />
      {recordingGap ? <p className="inline-warning" role="alert">{recordingGap}</p> : null}
      {audioSavedOnly ? (
        <div className="review-action-callout" role="status">
          <div className="review-action-callout__copy">
            <AlertCircle size={16} aria-hidden="true" />
            <span><strong>录音已保存</strong>，本场未识别到有效发言，因此未启动会议纪要生成。</span>
          </div>
          <button type="button" className="secondary-button compact-button" onClick={() => setActiveTab("audio")}>
            回放录音
          </button>
        </div>
      ) : null}
      {sourceBlocked && !audioSavedOnly ? (
        <div className="review-action-callout" role="status">
          <div className="review-action-callout__copy">
            <AlertCircle size={16} aria-hidden="true" />
            <span>原文残缺或不足。请先核对会议文字，或从保存录音补识别。</span>
          </div>
          <button type="button" className="secondary-button compact-button" onClick={() => setActiveTab("transcript")}>核对会议文字</button>
        </div>
      ) : null}
      {!audioSavedOnly && reviewJobEntries.some(({ job }) => providerNotConfigured(job) && job?.status === "retry_wait") ? (
        <p className="inline-warning" role="status">
          AI 尚未配置。配置 AI 后会继续生成会后产物。
        </p>
      ) : null}
      {!audioSavedOnly && failedReviewJobNames.length ? (
        <p className="inline-error review-failure-summary" role="status">
          <strong>部分 AI 内容未完成</strong>
          <span>
            {failedReviewJobNames.join(" ")}可使用对应的重试按钮重新生成。
          </span>
        </p>
      ) : null}
    </>
  );
}

type HeaderProps = Pick<ReviewModel, "status" | "navigation" | "props" | "audio" | "correction">;

function CorrectionStatus({ props, status, navigation, correction }: Omit<HeaderProps, "audio">) {
  const { onRetryTranscriptCorrection, onRefresh, state } = props;
  const { activeTab, showEvidence } = navigation;
  const { correctionService, firstUncorrectedSegment, jobErrors } = status;
  const { transcriptCorrection, retryHint, retryingTranscriptCorrection, retryTranscriptCorrection,
    setTranscriptCorrectionError, correctionReceipt, transcriptCorrectionError } = correction;
  return (
    <>
      <ReviewCorrection summary={transcriptCorrection} availability={correctionService.state}
        insideTranscript={activeTab === "transcript"} busy={retryingTranscriptCorrection} retryHint={retryHint}
        onEvidence={firstUncorrectedSegment ? () => showEvidence(firstUncorrectedSegment.segmentId) : undefined}
        onRetry={onRetryTranscriptCorrection ? retryTranscriptCorrection : undefined}
        onRefresh={onRefresh ? () => {
          void Promise.resolve().then(onRefresh).catch(() => setTranscriptCorrectionError("无法刷新校对状态，请稍后重试。"));
        } : undefined} />
      {correctionService.state !== "disabled" && correctionReceipt?.meetingId === state.meetingId ? <p role="status">
        {transcriptCorrection.state === "corrected" ? `已校对 ${transcriptCorrection.verified}/${transcriptCorrection.total} 段。` : correctionReceipt.message}
      </p> : null}
      {correctionService.state !== "disabled" && transcriptCorrectionError ? (
        <p className="inline-error" role="alert">
          {transcriptCorrectionError}
        </p>
      ) : null}
      {Object.entries(jobErrors).map(([kind, error]) => error ? (
        <div key={kind} className="toast toast--error" role="alert">{error}</div>
      ) : null)}
    </>
  );
}

export function ReviewStatusHeader(model: HeaderProps) {
  const { recoveryApi, state, onReloadTranscript } = model.props;
  const { activeTab, setActiveTab } = model.navigation;
  const { needsRecovery, refreshAction } = model.status;
  const { audioDetail, readyAudioTracks } = model.audio;
  return (
    <>
      <GenerationStatus status={model.status} navigation={model.navigation} />
      <CorrectionStatus {...model} />
      <TranscriptRecoveryStatus diagnostic={state.diagnostics.transcript_backfill ?? state.diagnostics.transcriptBackfill}
        audioAvailable={Boolean(audioDetail?.assembled && audioDetail.playbackUrl || readyAudioTracks.length)}
        onOpenAudio={() => setActiveTab("audio")} />
      {recoveryApi && (
        <div className={needsRecovery ? "review-recovery" : "review-recovery review-recovery--secondary"}
          hidden={!needsRecovery && activeTab !== "audio" && activeTab !== "transcript"}>
          <RecoveryPanel key={state.meetingId} api={recoveryApi} meetingId={state.meetingId}
            separateSystemAudio={model.audio.separateSystemAudio} onMerged={async () => {
            await onReloadTranscript();
            await refreshAction();
          }} />
        </div>
      )}
    </>
  );
}
