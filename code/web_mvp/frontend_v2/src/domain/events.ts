import type { CopilotCard, CopilotState } from "./copilotV2";

export type SuggestionStatus =
  | "draft"
  | "validating"
  | "committed"
  | "rejected"
  | "superseded";

export type CorrectionStatus =
  | "pending"
  | "processing"
  | "no_change"
  | "changed"
  | "failed_preserved_original"
  | (string & {});

export type SuggestionFeedback =
  | "kept"
  | "ignored"
  | "false_positive"
  | "too_late";

export type RuntimeState =
  | "active"
  | "busy"
  | "idle"
  | "paused"
  | "offline"
  | "error"
  | "unknown";

export type ReviewJobKind = "minutes" | "approach" | "index";

export type ReviewDocumentKind =
  | "minutes"
  | "decisions"
  | "action_items"
  | "risks"
  | "transcript";

export type ReviewDocumentSource = "ai_generated" | "user_final" | "unknown";

export type MeetingTitleSource = "user" | "ai" | "import" | "fallback" | "unknown";

export type ReviewJobStatus =
  | "pending"
  | "running"
  | "retry_wait"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "unknown";

export type LoadState = "idle" | "loading" | "ready" | "error";

export type DataDeletionScope = "recording" | "derived" | "transcript" | "all";

export type DataRetentionPolicy =
  | "local_until_user_deletes"
  | "30_days"
  | "90_days"
  | "365_days";

export interface DataGovernanceSettings {
  retentionPolicy: DataRetentionPolicy;
  updatedAtMs: number;
}

export interface TranscriptSegment {
  recoveryJobId?: string;
  recoveryProvenance?: {
    jobId: string; track: "microphone" | "system_audio"; epoch: number;
    startSample: number; endSample: number; audioDigest: string; coverageDigest: string;
    candidateVersion: number; timing: "whole_audio_range"; recognition: "local_batch_asr";
    correction: "not_requested"; userEdited: boolean;
  };
  meetingId: string;
  segmentId: string;
  finalId: string;
  transcriptSeq: number;
  text: string;
  normalizedText: string;
  startedAtMs: number | null;
  endedAtMs: number | null;
  sourceTrack?: "microphone" | "system_audio" | "uploaded_file" | null;
  revision: number;
  evidenceHash: string;
  speakerId?: string | null;
  speakerLabel?: string | null;
  speakerConfidence?: number | null;
  speakerAttributionRevision?: number;
  speakerAttributionSource?: string | null;
  speakerAttributionReason?: string | null;
  correctionStatus?: CorrectionStatus;
  correctionBeforeText?: string | null;
  correctionAfterText?: string | null;
  correctionErrorClass?: string | null;
  correctionUpdatedAtMs?: number | null;
  createdAtMs: number;
  updatedAtMs: number;
}

export interface SemanticParagraph {
  meetingId: string;
  paragraphId: string;
  revision: number;
  text: string;
  startMs: number | null;
  endMs: number | null;
  status: "active" | "stable";
  checkpointIds: string[];
  speakerId?: string | null;
  speakerLabel?: string | null;
  speakerConfidence?: number | null;
  createdAtMs: number;
  updatedAtMs: number;
}

export interface MeetingSpeaker {
  meetingId: string;
  speakerId: string;
  speakerLabel: string;
  labelSource?: "auto" | "user";
  labelLocked?: boolean;
  ordinal: number;
  createdAtMs: number;
  updatedAtMs: number;
}

export interface ActivePartial {
  segmentId: string;
  text: string;
  startedAtMs: number | null;
  endedAtMs?: number | null;
  textTruncated?: boolean;
  sourceTextCharacters?: number | null;
  updatedAtMs: number;
}

export function isPartialTextTruncated(partial: ActivePartial): boolean {
  const sourceLength = partial.sourceTextCharacters;
  return partial.textTruncated === true
    || (sourceLength != null && Number.isSafeInteger(sourceLength)
      && sourceLength > Array.from(partial.text).length);
}

export function isCompletePartialText(partial: ActivePartial): boolean {
  const text = partial.text.trim();
  return text.length > 0 && text.length <= 4_000 && !isPartialTextTruncated(partial);
}

export function isPartialCoveredBySegment(
  partial: ActivePartial,
  segment: Pick<TranscriptSegment, "segmentId" | "text" | "normalizedText" | "startedAtMs" | "endedAtMs">,
): boolean {
  if (partial.segmentId !== segment.segmentId) return false;
  // Older browser previews carry no end span: retain their same-id rule.
  if (partial.endedAtMs == null) return !isPartialTextTruncated(partial);
  const start = partial.startedAtMs;
  const end = partial.endedAtMs;
  if (start !== null && Number.isSafeInteger(start) && Number.isSafeInteger(end)
    && start >= 0 && end > start && segment.startedAtMs !== null && segment.endedAtMs !== null
    && segment.startedAtMs <= start && segment.endedAtMs >= end) return true;
  const text = partial.text.trim();
  return isCompletePartialText(partial)
    && (segment.text.trim().includes(text) || segment.normalizedText.trim().includes(text));
}

export interface SuggestionContextEvidence {
  segmentId: string;
  evidenceHash: string;
  revision: number;
}

export interface Suggestion {
  suggestionId: string;
  meetingId: string;
  jobId: string | null;
  generationId: string;
  kind?: "follow_up" | "answer";
  questionText?: string | null;
  evidenceSegmentId: string;
  evidenceTranscriptSeq: number;
  evidenceHash: string;
  stateRevision: number;
  contextEvidence?: SuggestionContextEvidence[];
  supersedesSuggestionId?: string | null;
  sourceEvidence?: DocumentSourceEvidence[];
  status: SuggestionStatus;
  draftText: string;
  draftSeq: number;
  text: string | null;
  finalDraftSeq: number | null;
  runtime?: string | null;
  provider?: string | null;
  model?: string | null;
  ttftMs?: number | null;
  completedMs?: number | null;
  errorClass?: string | null;
  feedback: SuggestionFeedback | null;
  createdAtMs: number;
  updatedAtMs: number;
  committedAtMs: number | null;
  formalAi?: FormalAiProvenance | null;
}

export interface FormalAiEvidence {
  segmentIds: string[];
  quote: string;
  evidenceHash?: string | null;
  stateRevision?: number | null;
}

export interface FormalAiProvenance {
  source: "llm_first";
  jobId: string;
  batchId: string;
  provider: string;
  model: string;
  llmCalled: true;
  evidence: FormalAiEvidence;
}

export interface TopicProjection {
  id: string;
  text: string;
  status: "active" | "changed" | "expired" | "unknown";
  evidenceSegmentIds: string[];
  updatedAtMs: number | null;
  lastUpdatedSeq?: number;
  formalAi?: FormalAiProvenance | null;
}

export interface OpenQuestionProjection {
  id: string;
  text: string;
  status: "open" | "carried_over" | "answered" | "expired" | "unknown";
  evidenceSegmentIds: string[];
  updatedAtMs: number | null;
  version?: number;
  firstSeenSeq?: number;
  lastUpdatedSeq?: number;
  formalAi?: FormalAiProvenance | null;
}

export type CoachDecisionOrigin =
  | "pi"
  | "local_reflex"
  | "direct_intelligence"
  | "direct_fallback";

export type CoachDecisionStatus =
  | "intervention"
  | "not_triggered"
  | "protected_silent"
  | "timed_out"
  | "failed"
  | "stale";

export type CoachLifecycleAction = "retain" | "retract" | "deprioritize";
export type CoachLifecycleStatus = "resolved" | "retracted" | "superseded";

export type LocalReflexKind =
  | "missing_next_step"
  | "communication_clarity"
  | "strong_objection"
  | "pending_question";

export const LOCAL_REFLEX_EVENT_TYPES = {
  missing_next_step: "execution_gap",
  communication_clarity: "communication_clarity",
  strong_objection: "discovery_gap",
  pending_question: "question_to_user",
} as const satisfies Record<LocalReflexKind, NonNullable<FollowUpProjection["coachEventType"]>>;

export interface CoachAgentToolError {
  tool?: string;
  code?: string;
}

export interface CoachAgentMetrics {
  elapsedMs?: number;
  decisionLatencyMs?: number;
  ttftMs?: number;
  turns?: number;
  toolCalls?: number;
  contextReads?: number;
  checklistReviews?: number;
  historySearches?: number;
  historyResults?: number;
  decisionLatencyBudgetMs?: number;
  decisionTimeoutMs?: number;
  promptCharacters?: number;
  sessionMessageCountBefore?: number;
  sidecarQueueMs?: number;
  bridgeStartupMs?: number;
  bridgeRoundTripMs?: number;
  jobQueueLatencyMs?: number;
  jobBudgetRemainingAtCoachStartMs?: number;
  softBudgetRemainingAtCoachStartMs?: number;
  softProviderBudgetMs?: number;
  softDeadlineAtMs?: number;
  softCutoffElapsedMs?: number;
  softTimeoutProjectionAtMs?: number;
  lateResultCompletedAtMs?: number;
  providerTimeoutMs?: number;
  coachSkillVersion?: number;
  checklistReviewed?: boolean;
  withinLatencyBudget?: boolean;
  sessionReused?: boolean;
  bridgeProcessReused?: boolean;
  correctionLaneActiveAtCoachStart?: boolean;
  interventionSuppressed?: boolean;
  fallbackSuppressed?: boolean;
  coachSkillId?: string;
  suppressionReason?: string;
  checklistItemIds?: string[];
  toolNames?: string[];
  toolErrors?: CoachAgentToolError[];
  timings?: {
    clock?: "unix_epoch_ms" | "monotonic_ms";
    startedAtMs?: number;
    firstTokenAtMs?: number;
    completedAtMs?: number;
  };
  usage?: {
    promptTokens?: number;
    completionTokens?: number;
    totalTokens?: number;
  };
}

export interface CoachDecisionProjection extends ContributionFields {
  /** Latest discussion snapshot included in this analysis, not its completion time. */
  frozenAtMs?: number;
  sourceEvidence?: DocumentSourceEvidence[];
  provenanceVersion?: string;
  origin?: CoachDecisionOrigin;
  status?: CoachDecisionStatus;
  statusReason?: string;
  decisionReason?: string;
  runId?: string;
  decisionId?: string;
  evidenceRevision?: string | number;
  meetingId?: string;
  jobId?: string;
  triggered?: boolean;
  createdAtMs?: number;
  completedAtMs?: number;
  deadlineAtMs?: number;
  softDeadlineAtMs?: number;
  softCutoffElapsedMs?: number;
  softTimeoutProjectionAtMs?: number;
  deliveryStatus?: "on_time" | "too_late" | "not_applicable";
  softCutoffTriggered?: boolean;
  lateResultDiscarded?: boolean;
  validUntil?: number;
  promptProfile?: string;
  answerId?: string;
  revision?: number;
  triggerType?: string;
  userRequest?: string;
  lifecycleAction?: CoachLifecycleAction;
  lifecycleRefresh?: boolean;
  lifecycleStatus?: CoachLifecycleStatus;
  supersedesDecisionId?: string | null;
  supersededBy?: string | null;
  agentMetrics?: CoachAgentMetrics;
}

export interface PiCoachingEvidenceRef {
  segmentId: string;
  quote: string;
}

export interface PiCoachingFollowUp {
  question: string;
  answerAngle: string;
}

export interface PiCoachingPackage {
  headline: string;
  questionIntent: string;
  coreJudgement: string;
  whyItMatters: string;
  sayThisAddition: string;
  missingPoints: string[];
  constraints: string[];
  risks: string[];
  nextActions: string[];
  likelyFollowUps: PiCoachingFollowUp[];
  evidenceRefs: PiCoachingEvidenceRef[];
  confidence: number;
}

export interface MaterialContextSnapshot {
  materialSetId: string;
  materialContextRevision: number;
  catalogTruncated: boolean;
  catalogIsEvidence: false;
  attachmentCatalog: {
    attachmentId: string;
    title: string;
    versionId: string;
    coverage: {
      authorizedSpanCount: number;
      authorizedCharacters: number;
      providedSpanCount: number;
      providedCharacters: number;
      completeRead: boolean;
      selection: "selected_spans" | "whole_document";
    };
  }[];
}

export interface ContributionFields {
  analysisKind?: string;
  proposalType?: "grounded_fact" | "professional_proposal" | "external_claim";
  topicId?: string;
  analysisBasisRevision?: number;
  supportingFacts?: { text: string; sourceRef: string }[];
  assumptions?: string[];
  materialContext?: MaterialContextSnapshot;
}

export interface CoachUiRenderReceipt {
  meetingId: string;
  jobId: string;
  decisionId: string;
  eventSeq: number;
  inputVersion: number;
  draftSeq: 0;
}

export interface FollowUpProjection extends ContributionFields {
  /** Latest discussion snapshot included in this analysis, not its completion time. */
  frozenAtMs?: number;
  uiRenderReceipt?: CoachUiRenderReceipt;
  sourceEvidence?: DocumentSourceEvidence[];
  question: string;
  reason: string;
  /** Product-facing aliases; legacy question/reason remain supported. */
  sayThis?: string;
  whyNow?: string;
  evidenceSegmentIds: string[];
  evidenceQuote: string;
  urgency: "low" | "medium" | "high";
  coachEventType?:
    | "question_to_user"
    | "commitment_risk"
    | "goal_at_risk"
    | "contradiction"
    | "communication_clarity"
    | "decision_readiness"
    | "execution_gap"
    | "discovery_gap"
    | "experiment_gap";
  title?: string;
  confidence?: number;
  provenanceVersion?: string;
  origin?: CoachDecisionOrigin;
  localReflexKind?: LocalReflexKind;
  status?: CoachDecisionStatus;
  statusReason?: string;
  decisionReason?: string;
  runId?: string;
  decisionId?: string;
  evidenceRevision?: string | number;
  validUntil?: number;
  promptProfile?: string;
  answerId?: string;
  revision?: number;
  triggerType?: string;
  userRequest?: string;
  coachingPackage?: PiCoachingPackage;
  lifecycleAction?: CoachLifecycleAction;
  lifecycleStatus?: CoachLifecycleStatus;
  supersedesDecisionId?: string | null;
  supersededBy?: string | null;
  formalAi?: FormalAiProvenance | null;
}

/** Keep semantic follow-ups out of the private-coach card and its history. */
export function isCoachInterventionProjection(value: FollowUpProjection): boolean {
  if (value.origin === "local_reflex") {
    return isLocalReflexCoachProjection(value);
  }
  if (value.status !== undefined) return value.status === "intervention";
  if (value.origin === "direct_intelligence") return false;
  if (value.origin === "pi" || value.origin === "direct_fallback") return true;
  return Boolean(value.coachEventType);
}

export function isLocalReflexCoachProjection(value: FollowUpProjection): boolean {
  if (value.origin !== "local_reflex" || value.status !== "intervention" ||
      !value.localReflexKind || !value.coachEventType) return false;
  return LOCAL_REFLEX_EVENT_TYPES[value.localReflexKind] === value.coachEventType &&
    Boolean(value.sayThis?.trim()) && Boolean(value.whyNow?.trim()) &&
    Boolean(value.evidenceQuote.trim()) && value.evidenceSegmentIds.some((item) => Boolean(item.trim())) &&
    typeof value.validUntil === "number" && Number.isFinite(value.validUntil);
}

export interface CoachHistoryEntry extends FollowUpProjection {
  historyId: string;
  createdAtMs: number;
}

export interface CoachDueWorkItem {
  itemId: string;
  status: "due";
  nextCheckAtMs: number;
  coachEventType?: FollowUpProjection["coachEventType"];
  title?: string | null;
  evidenceSegmentIds: string[];
  evidenceQuote: string;
  createdAtMs: number;
}

export interface RecentContextEntry {
  contextId: string;
  kind: "topic" | "decision" | "question";
  title: string;
  summary: string | null;
  updatedAtMs: number;
  evidenceSegmentIds: string[];
  formalAi?: FormalAiProvenance | null;
}

export type MeetingFactKind = "decision" | "action_item" | "risk" | "open_question";

export type MeetingFactStatus =
  | "candidate"
  | "confirmed"
  | "dismissed"
  | "open"
  | "in_progress"
  | "done"
  | "unknown"
  | (string & {});

export interface EvidenceSpan {
  segmentId: string;
  transcriptSeq: number;
  startMs: number | null;
  endMs: number | null;
  quote: string;
}

export interface MeetingFactBase {
  sourceMessageId?: string | null;
  sourceEvidence?: DocumentSourceEvidence[];
  evidenceStatus?: "valid" | "stale" | "unknown";
  id: string;
  text: string;
  status: MeetingFactStatus;
  confidence: number | null;
  evidenceSegmentIds: string[];
  evidenceSpans: EvidenceSpan[];
  updatedAtMs: number;
  version?: number;
  firstSeenSeq?: number;
  lastUpdatedSeq?: number;
  formalAi?: FormalAiProvenance | null;
}

export type DecisionCandidate = MeetingFactBase;

export interface ActionItemProjection extends MeetingFactBase {
  owner: string | null;
  deadline: string | null;
}

export interface RiskProjection extends MeetingFactBase {
  mitigation: string | null;
}

export type MeetingFact = DecisionCandidate | ActionItemProjection | RiskProjection;

export interface RuntimeIndicator {
  state: RuntimeState;
  label: string;
  level: number | null;
  detail: string | null;
  reason?: string | null;
  decision?: string | null;
  errorClass?: string | null;
  jobId?: string | null;
  topicId?: string | null;
  analysisBasisRevision?: number | null;
  inputTranscriptSeq?: number | null;
  lastSemanticSeq?: number | null;
  understandingStatus?: "waiting_reanalysis" | "reanalysis_queued" | "reanalysis_running" | "revision_deferred" | "reanalysis_deferred" | "partial_review";
  capabilities?: Record<string, RuntimeIndicator>;
}

export type MeetingCaptureState = "active" | "recoverable" | "inactive";

export interface MeetingCaptureSummary {
  state: MeetingCaptureState;
  activeTrackCount: number;
  trackCount: number;
  lastHeartbeatAtMs: number | null;
  leaseUntilMs: number | null;
}

export interface MeetingRuntime {
  phase: "live" | "ending" | "ended" | "unknown";
  capture?: MeetingCaptureSummary;
  recording: RuntimeIndicator;
  input: RuntimeIndicator;
  ai: RuntimeIndicator;
  elapsedMs: number | null;
}

export interface MinutesArtifact {
  meetingId: string;
  jobId: string;
  version: number;
  status: "ready" | "degraded" | "unknown";
  markdown: string;
  structured: Record<string, unknown> | null;
  createdAtMs: number;
  updatedAtMs: number;
}

export interface ApproachCard {
  cardId: string | null;
  cardType: string;
  suggestionText: string;
  triggerReason: string | null;
  evidenceQuote: string | null;
  evidenceSegmentIds: string[];
  confidence: number | null;
}

export interface ApproachReview {
  cards: ApproachCard[];
  degraded: boolean | null;
  updatedAtMs: number | null;
  jobId?: string | null;
  createdAtMs?: number | null;
}

export interface ReviewJob {
  id: string | null;
  meetingId: string;
  kind: ReviewJobKind;
  status: ReviewJobStatus;
  attempts: number;
  maxAttempts: number | null;
  errorClass: string | null;
  errorMessage?: string | null;
  retryable?: boolean;
  output: Record<string, unknown> | null;
  updatedAtMs: number | null;
  completedAtMs: number | null;
}

export type ReviewJobs = Partial<Record<ReviewJobKind, ReviewJob>>;

export interface ReviewDocument {
  documentId: string | null;
  meetingId: string;
  kind: ReviewDocumentKind;
  revision: number;
  sourceRevision: number | null;
  contentJson: unknown;
  aiVersion: number;
  userVersion: number;
  source: ReviewDocumentSource;
  dirtyState: string | null;
  updatedAtMs: number;
}

export interface ReviewDocumentRevision {
  revision: number;
  author: string;
  source: ReviewDocumentSource;
  contentJson: unknown;
  patch: unknown;
  createdAtMs: number;
}

export type ReviewDocuments = Partial<Record<ReviewDocumentKind, ReviewDocument>>;

export type ImportJobStage =
  | "reading"
  | "normalizing"
  | "transcribing"
  | "correcting"
  | "reviewing"
  | "completed"
  | "unknown";

export interface ImportJob {
  sourceAvailable?: boolean;
  id: string | null;
  meetingId: string | null;
  status: ReviewJobStatus | "deferred";
  stage: ImportJobStage;
  progress: number | null;
  errorClass: string | null;
  errorMessage: string | null;
  retryable: boolean;
  updatedAtMs: number | null;
}

export interface MeetingAudioSummary {
  status: "recording" | "saved" | "assembling" | "failed" | "partial_failure" | "unknown";
  chunkCount: number;
  durationMs: number;
  fileSizeBytes: number;
  tracks: string[];
}

export type MeetingInputSource = "microphone" | "system_audio" | "dual_track";
export type LiveAnalysisProfile = "participation" | "legacy";
export type MeetingCorrectionMode = "local_and_llm" | "llm_only";

export interface MeetingPreparationInput {
  liveAnalysisProfile?: LiveAnalysisProfile;
  correctionMode?: MeetingCorrectionMode;
  title?: string | null;
  hotwords: string[];
  inputSource: MeetingInputSource;
  inputDeviceId: string | null;
  inputDeviceName: string | null;
  noticeAcknowledged: true;
  presetId?: "general" | "decision" | "project" | "interview" | "brainstorm";
  meetingGoal?: string | null;
  participantRole?: string | null;
  focusPoints?: string[];
  outputFormat?: "standard" | "decision_log" | "action_plan" | "brief";
  proactiveSuggestionPolicy?: "off" | "low_frequency" | "standard";
}

export interface MeetingPreparationSnapshot {
  liveAnalysisProfile?: LiveAnalysisProfile;
  correctionMode?: MeetingCorrectionMode;
  meetingId: string;
  hotwords: string[];
  inputSource: MeetingInputSource;
  inputDeviceId: string | null;
  inputDeviceName: string | null;
  noticeAcknowledged: boolean;
  presetId: NonNullable<MeetingPreparationInput["presetId"]>;
  meetingGoal: string | null;
  participantRole: string | null;
  focusPoints: string[];
  outputFormat: NonNullable<MeetingPreparationInput["outputFormat"]>;
  proactiveSuggestionPolicy: NonNullable<MeetingPreparationInput["proactiveSuggestionPolicy"]>;
  version: number;
  updatedAtMs: number;
}

export type AskAiScope = "selection" | "recent" | "chapter" | "meeting" | "project";

interface ProjectSourceEvidence {
  sourceId: string;
  sourceMeetingId?: string | null;
  projectId: string;
  title: string;
  versionId: string;
  version: number;
  contentHash: string;
  locator: Record<string, unknown>;
  quote: string;
  contextRevision: number;
}

export interface ProjectDocumentSourceEvidence extends ProjectSourceEvidence {
  sourceType: "document";
  documentId: string;
  retrievalMode?: "fts5_span" | "document_summary";
  summarySource?: "extractive" | "llm";
}

export interface ProjectStateSourceEvidence extends ProjectSourceEvidence {
  sourceType: "project_state";
  documentId: string | null;
  retrievalMode?: "project_state";
}

export interface MeetingAttachmentSourceEvidence {
  ordinal?: number;
  sourceType: "meeting_attachment"; sourceId: string; setId: string; meetingId: string; attachmentId: string;
  title: string; versionId: string; version: number; contentHash: string; locator: Record<string, unknown>; quote: string; contextRevision: number;
}
export type DocumentSourceEvidence = ProjectDocumentSourceEvidence | ProjectStateSourceEvidence | MeetingAttachmentSourceEvidence;

export interface TranscriptSourceEvidence {
  sourceType?: "transcript";
  revision?: number;
  evidenceHash?: string;

  segmentId: string;
  transcriptSeq: number;
  startMs: number | null;
  endMs: number | null;
  quote: string;
}

export type AskAiEvidence = TranscriptSourceEvidence | DocumentSourceEvidence;

export interface AskAiMessage {
  messageId: string;
  threadId: string;
  meetingId: string;
  role: "user" | "assistant";
  content: string;
  scope: AskAiScope;
  evidence: AskAiEvidence[];
  evidenceStatus?: "valid" | "stale" | "unknown";
  status: "pending" | "completed" | "failed";
  errorClass: string | null;
  pinnedKind: "note" | "fact" | "action_item" | null;
  createdAtMs: number;
  updatedAtMs: number;
}

export interface AskAiThread {
  threadId: string;
  title: string;
  createdAtMs: number;
  updatedAtMs: number;
  messages: AskAiMessage[];
}

export type MeetingNoteStatus = "active" | "archived" | "deleted";
export type MeetingNoteSourceKind = "selection" | "ask_ai" | "manual";

export interface MeetingNoteEvidence {
  ordinal: number;
  meetingId: string | null;
  segmentId: string;
  transcriptSeq: number | null;
  startMs: number | null;
  endMs: number | null;
  quote: string;
}

export interface MeetingNote {
  standalone?: boolean;
  sourceEvidence?: DocumentSourceEvidence[];
  evidenceStatus?: "valid" | "stale" | "unknown";
  noteId: string;
  meetingId: string | null;
  title: string;
  body: string;
  sourceKind: MeetingNoteSourceKind;
  sourceMessageId: string | null;
  version: number;
  status: MeetingNoteStatus;
  createdAtMs: number;
  updatedAtMs: number;
  evidence: MeetingNoteEvidence[];
}

export interface MeetingChapter {
  chapterId: string;
  index: number;
  title: string;
  text: string;
  startMs: number | null;
  endMs: number | null;
  paragraphIds: string[];
  evidenceSegmentIds: string[];
}

export interface AudioChunk {
  track: string;
  epoch: number;
  chunkSeq: number;
  sampleRateHz: number;
  sampleCount: number;
  durationMs: number;
  fileSizeBytes: number;
  status: "committed" | "missing" | "corrupted" | "unknown";
  createdAtMs: number | null;
}

export interface MeetingAudio extends MeetingAudioSummary {
  meetingId: string;
  assembled: boolean;
  playbackUrl: string | null;
  format: string | null;
  chunks: AudioChunk[];
}

export interface MeetingHistoryItem {
  projectId?: string | null;
  projectName?: string | null;
  meetingId: string;
  title: string | null;
  titleSource?: MeetingTitleSource;
  phase: "live" | "ended" | "unknown";
  startedAtMs: number | null;
  endedAtMs: number | null;
  createdAtMs: number;
  updatedAtMs: number;
  segmentCount: number;
  suggestionCount: number;
  audioDurationMs: number;
  hasMinutes: boolean;
  capture?: MeetingCaptureSummary;
  reviewJobs?: ReviewJobs;
  importJob?: ImportJob | null;
  audioStatus?: MeetingAudioSummary["status"];
}

export interface MeetingHistory {
  meetings: MeetingHistoryItem[];
}

export interface MeetingHistoryCursor {
  beforeUpdatedAtMs: number;
  beforeMeetingId: string;
}

export interface MeetingHistoryPage extends MeetingHistory {
  hasMore: boolean;
  nextCursor: MeetingHistoryCursor | null;
}

export interface TranscriptPage {
  meetingId: string;
  afterTranscriptSeq: number;
  segments: TranscriptSegment[];
  hasMore: boolean;
  nextAfterTranscriptSeq: number;
}

export interface MeetingSnapshot {
  copilotV2?: CopilotState;
  liveAnalysisProfile?: LiveAnalysisProfile;
  liveAnalysisProfileLocked?: boolean;
  meetingId: string;
  title: string | null;
  titleSource?: MeetingTitleSource;
  updatedAtMs?: number;
  lastSeq: number;
  segments: TranscriptSegment[];
  semanticParagraphs?: SemanticParagraph[];
  activeParagraph?: SemanticParagraph | null;
  activePartial: ActivePartial | null;
  coachDueItems?: CoachDueWorkItem[];
  suggestions: Suggestion[];
  decisionCandidates: DecisionCandidate[];
  actionItems: ActionItemProjection[];
  risks: RiskProjection[];
  currentTopic: TopicProjection | null;
  openQuestions: OpenQuestionProjection[];
  followUp?: FollowUpProjection | null;
  semanticFollowUp?: FollowUpProjection | null;
  coachDecision?: CoachDecisionProjection | null;
  coachHistory: CoachHistoryEntry[];
  recentContextHistory: RecentContextEntry[];
  minutes: MinutesArtifact | null;
  approach: ApproachReview;
  reviewJobs: ReviewJobs;
  documents?: ReviewDocuments;
  importJob?: ImportJob | null;
  audio: MeetingAudioSummary;
  runtime: MeetingRuntime;
  diagnostics: Record<string, unknown>;
}

export interface MeetingEvent {
  meetingId: string;
  seq: number;
  eventId: string;
  type: string;
  aggregateType: string;
  aggregateId: string;
  occurredAtMs: number;
  correlationId: string | null;
  causationId: string | null;
  idempotencyKey: string;
  payload: Record<string, unknown>;
  publishedAtMs: number | null;
}

const REALTIME_AI_PROJECTION_EVENT_TYPES = new Set([
  "meeting.topic.updated",
  "meeting.open_question.updated",
  "meeting.intelligence.applied",
  "meeting.decision.updated",
  "meeting.action_item.updated",
  "meeting.risk.updated",
  "suggestion.draft.started",
  "suggestion.draft.delta",
  "suggestion.committed",
  "suggestion.superseded",
  "suggestion.evidence.remapped",
]);

export function isRealtimeAiProjectionEventType(type: string): boolean {
  return REALTIME_AI_PROJECTION_EVENT_TYPES.has(type);
}

export function isFormalLlmFirstPayload(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const payload = value as Record<string, unknown>;
  if (payload.source !== "llm_first" || payload.llm_called !== true) return false;
  if (!["job_id", "batch_id", "provider", "model"].every((key) =>
    typeof payload[key] === "string" && Boolean((payload[key] as string).trim()))) return false;
  const evidence = payload.evidence;
  if (evidence === null || typeof evidence !== "object" || Array.isArray(evidence)) return false;
  const segmentIds = (evidence as Record<string, unknown>).segment_ids;
  return Array.isArray(segmentIds) && segmentIds.some((item) => typeof item === "string" && Boolean(item.trim()));
}

function payloadRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function nonEmptyPayloadString(value: unknown): value is string {
  return typeof value === "string" && Boolean(value.trim());
}

/** Host invalidations can retract a known decision but never publish AI prose. */
export function isHostCoachInvalidationPayload(value: unknown): value is Record<string, unknown> {
  const payload = payloadRecord(value);
  if (!payload || payload.source !== "host_input_invalidation" || payload.llm_called !== false) return false;
  if ((payload.coach_intervention ?? payload.coachIntervention) != null || (payload.follow_up ?? payload.followUp) != null) return false;
  const decision = payloadRecord(payload.coach_decision ?? payload.coachDecision);
  if (!decision || decision.status !== "stale" || (decision.lifecycle_action ?? decision.lifecycleAction) !== "retract") return false;
  const id = decision.decision_id ?? decision.decisionId;
  const supersedes = decision.supersedes_decision_id ?? decision.supersedesDecisionId;
  return nonEmptyPayloadString(id) && nonEmptyPayloadString(supersedes) && id !== supersedes;
}

/**
 * Admit only the three deterministic local reflexes without weakening the
 * LLM-first contract for any other realtime projection.
 */
export function isLocalReflexCoachPayload(value: unknown): value is Record<string, unknown> {
  const payload = payloadRecord(value);
  if (!payload || payload.source !== "local_reflex" || payload.llm_called !== false ||
      payload.llm_call_status !== "not_called" || payload.runtime_used !== "local_reflex" ||
      payload.pi_provider_attempted !== false) return false;

  const intervention = payloadRecord(payload.coach_intervention ?? payload.coachIntervention);
  const decision = payloadRecord(payload.coach_decision ?? payload.coachDecision);
  const evidence = payloadRecord(payload.evidence);
  if (!intervention || !decision || !evidence ||
      intervention.origin !== "local_reflex" || decision.origin !== "local_reflex" ||
      intervention.runtime_used !== "local_reflex" || decision.runtime_used !== "local_reflex" ||
      intervention.pi_provider_attempted !== false || decision.pi_provider_attempted !== false ||
      decision.status !== "intervention") return false;

  const eventType = intervention.coach_event_type ?? intervention.coachEventType ??
    intervention.event_type ?? intervention.eventType;
  const localReflexKind = intervention.local_reflex_kind ?? intervention.localReflexKind;
  const segmentIds = intervention.evidence_segment_ids ?? intervention.evidenceSegmentIds;
  const contextSegmentIds = evidence.segment_ids ?? evidence.segmentIds;
  const validUntil = intervention.valid_until_ms ?? intervention.validUntilMs ??
    decision.valid_until_ms ?? decision.validUntilMs;
  return typeof localReflexKind === "string" &&
    localReflexKind in LOCAL_REFLEX_EVENT_TYPES &&
    LOCAL_REFLEX_EVENT_TYPES[localReflexKind as LocalReflexKind] === eventType &&
    nonEmptyPayloadString(intervention.say_this ?? intervention.sayThis) &&
    nonEmptyPayloadString(intervention.why_now ?? intervention.whyNow) &&
    nonEmptyPayloadString(intervention.evidence_quote ?? intervention.evidenceQuote) &&
    Array.isArray(segmentIds) && segmentIds.some(nonEmptyPayloadString) &&
    Array.isArray(contextSegmentIds) && contextSegmentIds.some(nonEmptyPayloadString) &&
    nonEmptyPayloadString(evidence.quote) &&
    typeof validUntil === "number" && Number.isFinite(validUntil);
}

export interface EventsPage {
  meetingId: string;
  afterSeq: number;
  lastSeq: number;
  events: MeetingEvent[];
  hasMore: boolean;
  nextAfterSeq: number;
}

export type ConnectionState = "idle" | "connecting" | "live" | "reconnecting" | "offline";

export interface MeetingViewState extends MeetingSnapshot {
  archivedTranscript: string;
  archivedSegmentCount: number;
  connection: ConnectionState;
  lastSyncedAtMs: number | null;
  transportError: string | null;
  ending: boolean;
  endError: string | null;
  fullTranscript: TranscriptSegment[];
  fullTranscriptState: LoadState;
  fullTranscriptError: string | null;
  audioDetail: MeetingAudio | null;
  audioLoadState: LoadState;
  audioError: string | null;
  speakers: MeetingSpeaker[];
  speakerLoadState: LoadState;
  speakerError: string | null;
}

export type MeetingAction =
  | { type: "copilot.delta"; meetingId: string; chunk: CopilotCard }
  | { type: "meeting.bound"; meetingId: string }
  | { type: "snapshot.received"; snapshot: MeetingSnapshot; receivedAtMs: number }
  | { type: "events.received"; events: MeetingEvent[]; receivedAtMs: number }
  | { type: "connection.changed"; connection: ConnectionState; error?: string | null }
  | { type: "meeting.ending" }
  | { type: "meeting.end_failed"; error: string }
  | { type: "suggestion.feedback_saved"; suggestionId: string; feedback: SuggestionFeedback }
  | { type: "fact.status_saved"; factType: MeetingFactKind; factId: string; status: MeetingFactStatus }
  | { type: "transcript.loading" }
  | { type: "transcript.received"; segments: TranscriptSegment[]; meetingId?: string }
  | { type: "transcript.failed"; error: string }
  | { type: "speakers.loading" }
  | { type: "speakers.received"; speakers: MeetingSpeaker[] }
  | { type: "speakers.failed"; error: string }
  | { type: "speaker.renamed"; speaker: MeetingSpeaker }
  | { type: "audio.loading" }
  | { type: "audio.received"; audio: MeetingAudio }
  | { type: "audio.failed"; error: string };
