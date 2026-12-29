import {
  type AskAiMessage,
  type AskAiScope,
  type AskAiThread,
  type CoachUiRenderReceipt,
  type DataDeletionScope,
  type DataGovernanceSettings,
  type DataRetentionPolicy,
  type DocumentSourceEvidence,
  type EventsPage,
  type ImportJob,
  type MeetingChapter,
  type MeetingFactKind,
  type MeetingFactStatus,
  type MeetingHistory,
  type MeetingHistoryCursor,
  type MeetingHistoryPage,
  type MeetingInputSource,
  type MeetingNote,
  type MeetingNoteEvidence,
  type MeetingNoteSourceKind,
  type MeetingNoteStatus,
  type MeetingPreparationInput,
  type MeetingPreparationSnapshot,
  type MeetingSnapshot,
  type MeetingSpeaker,
  type ReviewDocument,
  type ReviewDocumentKind,
  type ReviewDocumentRevision,
  type ReviewJobKind,
  type SuggestionFeedback,
  type TranscriptSegment,
} from "../../domain/events";
import { type CoachRequestOutcome } from "../coachRequestOutcome";
import { type MeetingAudioDerivedAsset, type MeetingAudioWithTracks } from "../schema";

export type ContributionIntent = "ask_question" | "compare_options" | "formulate_response" | "freeform";
export interface ContributionRequestOptions {
  intent: ContributionIntent;
  topicId?: string;
  expectedBasisRevision?: number;
  selectedSegmentIds?: string[];
}
export interface MeetingCreateOptions { materialSetId?: string; expectedMaterialSetRevision?: number; idempotencyKey?: string }
export interface DiscussionWorkItem { id: string; title: string; state: string; version: number; context: Record<string, unknown>; analysis_basis_revision?: number }

export interface ImportReadiness {
  reason?: "sherpa_model_missing";
  state: "ready" | "unavailable" | "unknown";
  message: string;
}

export interface CorrectionRetryReceipt {
  reason: "queued" | "in_flight" | "no_retryable_segments";
  segmentCount: number;
}

export interface MeetingApi {
  getDiscussion?(meetingId: string, signal?: AbortSignal): Promise<DiscussionWorkItem | null>;
  updateDiscussion?(meetingId: string, item: DiscussionWorkItem, changes: { title?: string; context?: Record<string, unknown>; state?: string }): Promise<DiscussionWorkItem>;
  createMeeting(
    meetingId: string,
    title?: string | null,
    inputSourceOrSignal?: MeetingInputSource | AbortSignal,
    signal?: AbortSignal,
    options?: MeetingCreateOptions,
  ): Promise<void>;
  saveMeetingPreparation(
    meetingId: string,
    preparation: MeetingPreparationInput,
    signal?: AbortSignal,
  ): Promise<void>;
  importRecording(file: File, title?: string, signal?: AbortSignal, deferTranscription?: boolean): Promise<ImportRecordingResult>;
  getImportReadiness?(extension: string, signal?: AbortSignal): Promise<ImportReadiness>;
  retryImportJob(meetingId: string, signal?: AbortSignal): Promise<ImportJob>;
  importOriginalUrl?(meetingId: string): string;
  updateMeetingTitle(meetingId: string, title: string, signal?: AbortSignal): Promise<void>;
  deleteMeeting(
    meetingId: string,
    scopeOrSignal?: DataDeletionScope | AbortSignal,
    signal?: AbortSignal,
  ): Promise<void>;
  getDataGovernanceSettings?(signal?: AbortSignal): Promise<DataGovernanceSettings>;
  updateDataGovernanceSettings?(
    retentionPolicy: DataRetentionPolicy,
    signal?: AbortSignal,
  ): Promise<DataGovernanceSettings>;
  listMeetings(signal?: AbortSignal): Promise<MeetingHistory>;
  listMeetingsPage?(query: MeetingHistoryQuery, signal?: AbortSignal): Promise<MeetingHistoryPage>;
  getSnapshot(meetingId: string, signal?: AbortSignal): Promise<MeetingSnapshot>;
  getTranscript(meetingId: string, signal?: AbortSignal): Promise<TranscriptSegment[]>;
  getSpeakers(meetingId: string, signal?: AbortSignal): Promise<MeetingSpeaker[]>;
  renameSpeaker(
    meetingId: string,
    speakerId: string,
    speakerLabel: string,
    signal?: AbortSignal,
  ): Promise<MeetingSpeaker>;
  getEvents(meetingId: string, afterSeq: number, signal?: AbortSignal): Promise<EventsPage>;
  getAudio(meetingId: string, signal?: AbortSignal): Promise<MeetingAudioWithTracks>;
  createMixedAudio?(meetingId: string, signal?: AbortSignal): Promise<MeetingAudioDerivedAsset>;
  exportMeeting(meetingId: string, format: MeetingExportFormat, signal?: AbortSignal): Promise<void>;
  exportDiagnosticBundle(signal?: AbortSignal): Promise<void>;
  saveReviewDocument(
    meetingId: string,
    kind: ReviewDocumentKind,
    expectedRevision: number,
    contentJson: unknown,
    signal?: AbortSignal,
  ): Promise<ReviewDocument>;
  getDocumentRevisions(
    meetingId: string,
    kind: ReviewDocumentKind,
    signal?: AbortSignal,
  ): Promise<ReviewDocumentRevision[]>;
  regenerateDocument(meetingId: string, kind: ReviewDocumentKind, signal?: AbortSignal, expectedJobId?: string | null): Promise<void>;
  retryReviewJob(meetingId: string, kind: ReviewJobKind, signal?: AbortSignal, expectedJobId?: string | null): Promise<void>;
  retryTranscriptCorrection(meetingId: string, signal?: AbortSignal): Promise<CorrectionRetryReceipt>;
  endMeeting(meetingId: string, signal?: AbortSignal): Promise<void>;
  saveSuggestionFeedback(
    meetingId: string,
    suggestionId: string,
    feedback: SuggestionFeedback,
    signal?: AbortSignal,
  ): Promise<void>;
  getCoachRequestStatus?(meetingId: string, jobId: string, signal?: AbortSignal): Promise<"pending" | "succeeded" | "failed" | "timed_out" | "no_change">;
  getCoachRequestOutcome?(meetingId: string, jobId: string, signal?: AbortSignal): Promise<CoachRequestOutcome>;
  requestCopilot?(meetingId: string, request: string, idempotencyKey: string, signal?: AbortSignal): Promise<string>;
  setCopilotAutomatic?(meetingId: string, automatic: boolean, signal?: AbortSignal): Promise<boolean>;
  requestRealtimeCoach?(
    meetingId: string,
    request: string,
    answerId?: string | null,
    signal?: AbortSignal,
    options?: ContributionRequestOptions,
  ): Promise<string | void>;
  saveFactStatus(
    meetingId: string,
    factType: MeetingFactKind,
    factId: string,
    status: MeetingFactStatus,
    signal?: AbortSignal,
  ): Promise<void>;
  updateFact?(
    meetingId: string,
    factId: string,
    changes: { text: string; owner?: string | null; deadline?: string | null; mitigation?: string | null },
    expectedVersion: number,
    signal?: AbortSignal,
  ): Promise<void>;
  mergeFacts?(
    meetingId: string,
    targetFactId: string,
    sourceFactId: string,
    expectedTargetVersion: number,
    expectedSourceVersion: number,
    signal?: AbortSignal,
  ): Promise<void>;
  markUiRendered(
    jobId: string,
    eventSeq: number,
    draftSeq: number,
    signal?: AbortSignal,
  ): Promise<void>;
  markCoachUiRendered?(receipt: CoachUiRenderReceipt, signal?: AbortSignal): Promise<void>;
  getMeetingPreparation?(meetingId: string, signal?: AbortSignal): Promise<MeetingPreparationSnapshot>;
  getMeetingPreparationVersions?(meetingId: string, signal?: AbortSignal): Promise<MeetingPreparationSnapshot[]>;
  getChapters?(meetingId: string, query?: string, signal?: AbortSignal): Promise<MeetingChapter[]>;
  getAskThreads?(meetingId: string, signal?: AbortSignal): Promise<AskAiThread[]>;
  askMeeting?(
    meetingId: string,
    input: {
      question: string;
      scope: AskAiScope;
      threadId?: string | null;
      segmentIds?: string[];
      chapterId?: string | null;
      recentMinutes?: 1 | 3 | 5 | 10;
      intent?: "catch_up";
      includeKnowledge?: boolean;
    },
    onDelta: (text: string) => void,
    signal?: AbortSignal,
  ): Promise<{ threadId: string; message: AskAiMessage }>;
  pinAskMessage?(
    meetingId: string,
    messageId: string,
    pinnedKind: AskAiMessage["pinnedKind"],
    signal?: AbortSignal,
  ): Promise<AskAiMessage>;
  listNotes?(
    query?: { meetingId?: string | null; status?: MeetingNoteStatus | "all"; query?: string; limit?: number },
    signal?: AbortSignal,
  ): Promise<MeetingNote[]>;
  listNotesPage?(query?: { meetingId?: string | null; status?: MeetingNoteStatus | "all"; query?: string; limit?: number; cursor?: string | null }, signal?: AbortSignal): Promise<{ items: MeetingNote[]; nextCursor: string | null; hasMore: boolean }>;
  getNote?(noteId: string, signal?: AbortSignal): Promise<MeetingNote>;
  createNote?(
    meetingId: string | null,
    input: {
      title?: string;
      body: string;
      sourceKind: MeetingNoteSourceKind;
      sourceMessageId?: string | null;
      evidence?: Array<Omit<MeetingNoteEvidence, "ordinal" | "meetingId"> & { meetingId?: string | null }>;
    },
    signal?: AbortSignal,
  ): Promise<MeetingNote>;
  updateNote?(
    noteId: string,
    expectedVersion: number,
    changes: { title?: string; body?: string; status?: MeetingNoteStatus },
    signal?: AbortSignal,
  ): Promise<MeetingNote>;
  deleteNote?(noteId: string, expectedVersion: number, signal?: AbortSignal): Promise<MeetingNote>;
  addNoteEvidence?(
    noteId: string,
    evidence: Array<Omit<MeetingNoteEvidence, "ordinal" | "meetingId"> & { meetingId?: string | null }>,
    signal?: AbortSignal,
  ): Promise<MeetingNote>;
  deleteNoteEvidence?(noteId: string, ordinal: number, signal?: AbortSignal): Promise<MeetingNote>;
  createMeetingEntity?(
    meetingId: string,
    input: {
      kind: "decision_candidate" | "action_item" | "risk" | "open_question";
      text: string;
      sourceMessageId?: string | null;
      evidence?: AskAiMessage["evidence"];
      sourceEvidence?: DocumentSourceEvidence[];
    },
    signal?: AbortSignal,
  ): Promise<void>;
  getLocalCapabilities?(signal?: AbortSignal): Promise<LocalCapabilityStatus>;
  importLocalCapabilityPackage?(
    file: File,
    signal?: AbortSignal,
  ): Promise<LocalCapabilityStatus>;
}

export type MeetingExportFormat = "markdown" | "docx" | "json";

export interface MeetingHistoryQuery {
  projectId?: string;
  query?: string;
  status?: "all" | "live" | "processing" | "ready" | "failed";
  limit?: number;
  cursor?: MeetingHistoryCursor | null;
}

export interface ImportRecordingResult {
  meetingId: string | null;
  job: ImportJob | null;
}

export type LocalRuntimeState = "ready" | "starting" | "idle" | "available" | "disabled" | "unavailable" | "failed" | "unknown";

export interface LocalRuntimeCapability {
  available: boolean | null;
  state: LocalRuntimeState;
  source: string;
  reason: string | null;
  processReady: boolean | null;
  processRunning: boolean | null;
  formats?: Record<string, boolean>;
}

export interface LocalCapabilityStatus {
  schemaVersion: string;
  platform: string;
  baseAppReady: boolean;
  installed: boolean;
  packageId: string | null;
  packageVersion: string | null;
  installedAt: string | null;
  realtimeAsrReady: boolean;
  fileAsrReady: boolean;
  restartRequired: boolean;
  signatureStatus: string | null;
  releaseScope: string | null;
  downloadPageUrl: string | null;
  importAvailable: boolean;
  errors: string[];
  deploymentMode?: "source" | "packaged" | "desktop" | "unknown";
  runtimeCapabilities?: {
    realtimeAsr: LocalRuntimeCapability;
    fileAsr: LocalRuntimeCapability;
    offlineRefinement: LocalRuntimeCapability;
  };
}
