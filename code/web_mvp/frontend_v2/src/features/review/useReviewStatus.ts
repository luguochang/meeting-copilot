import { useMemo, useState } from "react";
import type { MeetingViewState, ReviewJob, ReviewJobKind, TranscriptSegment } from "../../domain/events";
import { ApiError } from "../../api/client";
import { summarizeTranscriptCorrection } from "./transcriptCorrection";
import type { ReviewWorkspaceProps } from "./reviewTypes";
import {
  jobNames,
  correctionRetryHint,
  integrityWarning,
  needsSource,
  jobState,
  matchingArtifactOutput,
} from "./reviewJobs";
import { editableTranscript } from "./reviewDocumentValues";
import type { useReviewAudio } from "./useReviewAudio";
import type { useReviewEditors } from "./useReviewEditors";

function useGenerationStatus(state: MeetingViewState, transcript: TranscriptSegment[]) {
  const availability = state.diagnostics.correction_availability;
  const correctionService = availability && typeof availability === "object" ? availability as Record<string, unknown> : {};
  const authored = state.documents?.transcript?.source === "user_final";
  const authoredSpeech = authored && editableTranscript(state.documents?.transcript?.contentJson, []).some((s) => s.text.trim());
  const qualityPaused = !authored && (state.diagnostics.formal_derivation_status === "suppressed_by_asr_semantic_quality"
    || (Array.isArray(state.diagnostics.degradation_reasons)
      && state.diagnostics.degradation_reasons.includes("asr_semantic_quality_blocked")));
  const minutesJob = state.reviewJobs.minutes;
  const expiredBeforeSetup = useMemo(() => {
    const missingAi = state.importJob?.status === "succeeded" && correctionService.state === "unconfigured";
    const expired = (job?: ReviewJob) => missingAi && !qualityPaused && job?.status === "cancelled"
      && job.attempts === 0 && job.errorClass === "deadline_exceeded";
    return { minutes: expired(state.reviewJobs.minutes), approach: expired(state.reviewJobs.approach), index: false };
  }, [correctionService.state, qualityPaused, state.importJob?.status, state.reviewJobs]);
  const minutesOutput = matchingArtifactOutput(minutesJob, state.minutes?.jobId);
  const minutesQuality: "complete" | "degraded" | "unknown" = minutesOutput?.degraded === false ? "complete"
    : minutesOutput?.degraded === true ? "degraded" : "unknown";
  const minutesCorrectionDegraded = typeof minutesOutput?.correction_degraded === "boolean"
    ? minutesOutput.correction_degraded : null;
  const firstUncorrectedSegment = transcript.find((segment) => !["changed", "no_change"].includes(segment.correctionStatus ?? ""));
  const minutesRunning = minutesJob?.status === "running";
  const minutesJobFailed = ["failed", "cancelled"].includes(minutesJob?.status ?? "");
  const hasAnyTranscript = authored ? authoredSpeech : transcript.some((item) => item.normalizedText?.trim() || item.text?.trim());
  return {
    qualityPaused, authored, authoredSpeech, hasAnyTranscript, minutesJob, expiredBeforeSetup,
    minutesQuality, minutesCorrectionDegraded, firstUncorrectedSegment, minutesRunning, minutesJobFailed, correctionService,
  };
}

type GenerationStatus = ReturnType<typeof useGenerationStatus>;

function useJobProgress(state: MeetingViewState, { qualityPaused, expiredBeforeSetup }: GenerationStatus) {
  const reviewJobEntries = useMemo(
    () => (["minutes", "approach", "index"] as const).map((kind) => ({
      kind,
      job: state.reviewJobs[kind],
      state: expiredBeforeSetup[kind] ? { text: "需配置 AI", tone: "warning" } : jobState(state.reviewJobs[kind], qualityPaused),
      blockedByQuality: needsSource(state.reviewJobs[kind]) || (qualityPaused && (kind === "minutes" || kind === "approach")),
    })),
    [expiredBeforeSetup, qualityPaused, state.reviewJobs],
  );
  const failedReviewJobNames = reviewJobEntries
    .filter(({ kind, job, blockedByQuality }) => !expiredBeforeSetup[kind] && (
      job && ["failed", "cancelled"].includes(job.status) && !blockedByQuality
    ))
    .map(({ kind }) => {
      const hasContent = kind === "minutes" ? Boolean(state.minutes || state.documents?.minutes)
        : kind === "approach" ? state.approach.cards.length > 0 : false;
      return hasContent ? `${jobNames[kind]}本轮未完成，已保留内容请核对。` : `${jobNames[kind]}未能生成。`;
    });
  return { reviewJobEntries, failedReviewJobNames };
}

function useJobRetry(
  { state, onRetryReviewJob }: ReviewWorkspaceProps, refreshAction: NonNullable<ReviewWorkspaceProps["onRefresh"]>,
  { qualityPaused, hasAnyTranscript }: GenerationStatus,
) {
  const retryReviewJobRequest = onRetryReviewJob ?? (async () => {
    throw new Error("当前页面未连接会后任务重试接口");
  });
  const [retryingJobs, setRetryingJobs] = useState<Partial<Record<ReviewJobKind, boolean>>>({});
  const [jobErrors, setJobErrors] = useState<Partial<Record<ReviewJobKind, string>>>({});
  const retryReviewJob = async (kind: ReviewJobKind) => {
    if (retryingJobs[kind]) return;
    if (needsSource(state.reviewJobs[kind])) return;
    if (kind !== "index" && (qualityPaused || !hasAnyTranscript)) {
      setJobErrors((current) => ({
        ...current,
        [kind]: qualityPaused ? "识别语义质量不足，正式会后产物已暂停；请先核对会议文字。" : "尚无可确认的会议文字，暂不能生成会后产物。",
      }));
      return;
    }
    setRetryingJobs((current) => ({ ...current, [kind]: true }));
    setJobErrors((current) => ({ ...current, [kind]: undefined }));
    try {
      await retryReviewJobRequest(kind);
      await refreshAction();
    } catch (error) {
      setJobErrors((current) => ({
        ...current,
        [kind]: error instanceof Error ? error.message : `${jobNames[kind]}重试失败`,
      }));
    } finally {
      setRetryingJobs((current) => ({ ...current, [kind]: false }));
    }
  };
  return { retryingJobs, jobErrors, retryReviewJob };
}

export function useReviewStatus(
  props: ReviewWorkspaceProps, transcript: TranscriptSegment[],
  { transcriptEditor }: ReturnType<typeof useReviewEditors>,
  { audioDetail }: ReturnType<typeof useReviewAudio>,
) {
  const { state, onRefresh } = props;
  const refreshAction = onRefresh ?? (() => undefined);
  const generation = useGenerationStatus(state, transcript);
  const { authored, authoredSpeech, hasAnyTranscript } = generation;
  const { reviewJobEntries, failedReviewJobNames } = useJobProgress(state, generation);
  const retry = useJobRetry(props, refreshAction, generation);
  const savedHumanTranscript = authoredSpeech && Boolean(state.documents?.transcript?.documentId
    && state.documents.transcript.source === "user_final" && state.documents.transcript.userVersion > 0
    && state.documents.transcript.dirtyState === "saved" && transcriptEditor.saveState === "saved");
  const textProgressLabel = transcriptEditor.saveState !== "saved" ? "文字修改尚未保存"
    : authored && !authoredSpeech ? "人工文字为空"
    : savedHumanTranscript ? "人工文字已保存"
      : transcript.length ? "已有文字，待人工核对" : "暂无可核对文字";
  const recordingGap = integrityWarning(state.diagnostics.recording_integrity);
  const audioStatuses = [state.audio.status, audioDetail?.overallStatus, audioDetail?.status];
  const audioProgress = state.runtime.recording.state === "active" || audioStatuses.includes("recording")
    ? { tone: "working", label: "正在录音" }
    : recordingGap || audioStatuses.includes("partial_failure")
      ? { tone: "warning", label: "部分录音未成功，已保存部分可回放" }
      : audioStatuses.includes("failed")
        ? { tone: "error", label: "录音整理失败" }
        : audioStatuses.includes("assembling")
          ? { tone: "working", label: "录音整理中" }
          : state.audioDetail?.assembled || audioStatuses.includes("saved")
            ? { tone: "success", label: "录音已保存" }
            : { tone: "working", label: "录音状态待读取" };
  const sourceBlocked = reviewJobEntries.some(({ job }) => needsSource(job));
  const needsRecovery = !hasAnyTranscript || Boolean(recordingGap) || audioProgress.tone === "warning"
    || audioProgress.tone === "error";
  const audioSavedOnly = !hasAnyTranscript && audioProgress.tone === "success";
  const completedReviewSteps = (hasAnyTranscript ? 1 : 0)
    + (audioProgress.tone === "success" ? 1 : 0)
    + reviewJobEntries.filter(({ state: status }) => status.tone === "success").length;
  const reviewCompletionPercent = Math.round((completedReviewSteps / (2 + reviewJobEntries.length)) * 100);
  return { ...generation, ...retry, refreshAction, reviewJobEntries, failedReviewJobNames, savedHumanTranscript,
    textProgressLabel, recordingGap, audioProgress, sourceBlocked, needsRecovery, audioSavedOnly, reviewCompletionPercent };
}

export function useReviewCorrection(
  { state, onRetryTranscriptCorrection, onReloadTranscript }: ReviewWorkspaceProps,
  transcript: TranscriptSegment[], { correctionService, refreshAction }: ReturnType<typeof useReviewStatus>,
) {
  const retryTranscriptCorrectionRequest = onRetryTranscriptCorrection ?? (async () => {
    throw new Error("当前页面未连接转写校对重试接口");
  });
  const [retryingTranscriptCorrection, setRetryingTranscriptCorrection] = useState(false);
  const [transcriptCorrectionError, setTranscriptCorrectionError] = useState<string | null>(null);
  const [correctionReceipt, setCorrectionReceipt] = useState<{ meetingId: string; message: string } | null>(null);
  const retryHint = correctionRetryHint(correctionService);
  const transcriptCorrection = useMemo(
    () => summarizeTranscriptCorrection(transcript),
    [transcript],
  );

  const retryTranscriptCorrection = async () => {
    if (retryHint || retryingTranscriptCorrection || transcriptCorrection.state === "processing") return;
    setRetryingTranscriptCorrection(true);
    setTranscriptCorrectionError(null);
    setCorrectionReceipt(null);
    try {
      const receipt = await retryTranscriptCorrectionRequest();
      if (receipt) {
        const message = receipt.reason === "queued" ? `已提交 ${receipt.segmentCount} 段文字重新校对。`
          : receipt.reason === "in_flight" ? "已有校对任务正在处理本场文字。" : "本场目前没有需要重试的文字。";
        setCorrectionReceipt({ meetingId: state.meetingId, message });
      }
    } catch (error) {
      setTranscriptCorrectionError(
        error instanceof Error ? error.message : "转写校对重试失败",
      );
      if (error instanceof ApiError && error.status === 409) {
        await Promise.resolve().then(refreshAction).catch(() => undefined);
      }
      setRetryingTranscriptCorrection(false);
      return;
    }
    try {
      await refreshAction();
      await onReloadTranscript();
    } catch {
      setTranscriptCorrectionError("校对请求已受理。请刷新会议查看最新进度。");
    } finally { setRetryingTranscriptCorrection(false); }
  };
  return { transcriptCorrection, retryHint, retryingTranscriptCorrection, transcriptCorrectionError,
    setTranscriptCorrectionError, correctionReceipt, retryTranscriptCorrection };
}
