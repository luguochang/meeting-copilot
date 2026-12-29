import type {
  MeetingViewState,
  ReviewDocument,
  ReviewDocumentKind,
  ReviewDocumentRevision,
  ReviewJobKind,
  DocumentSourceEvidence,
} from "../../domain/events";
import type { CorrectionRetryReceipt, MeetingApi, MeetingExportFormat } from "../../api/client";
import type { MeetingAudioDerivedAsset } from "../../api/schema";
import type { KnowledgeApi } from "../../api/knowledge";
import type { ProjectOutcomesApi } from "../../api/projectOutcomes";
import type { ProjectReconcileApi } from "../../api/projectReconcile";
import type { TranscriptRecoveryApi } from "../../api/transcriptRecovery";

export type ReviewTab = "review" | "actions" | "transcript" | "audio" | "answers";

export interface ReviewWorkspaceProps {
  api?: Pick<MeetingApi, "getAskThreads" | "getCoachRequestStatus" | "createNote" | "listNotes">;
  recoveryApi?: TranscriptRecoveryApi;
  knowledgeApi?: KnowledgeApi; projectApi?: ProjectOutcomesApi; reconcileApi?: ProjectReconcileApi;
  onKnowledgeSource?: (source: DocumentSourceEvidence, meetingId?: string) => void;
  onOpenProject?: (projectId: string) => void;
  onOpenKnowledgeDocument?: (target: { documentId: string; projectId: string }) => void; onOpenProjectProposals?: (projectId: string) => void;
  state: MeetingViewState;
  onReloadTranscript(): Promise<void> | void;
  onReloadAudio(): void;
  onExport(format: MeetingExportFormat): Promise<void>;
  onSaveDocument?(kind: ReviewDocumentKind, expectedRevision: number, content: unknown): Promise<ReviewDocument>;
  onLoadDocumentRevisions?(kind: ReviewDocumentKind): Promise<ReviewDocumentRevision[]>;
  onRegenerateDocument?(kind: ReviewDocumentKind): Promise<void>;
  onRetryReviewJob?(kind: ReviewJobKind): Promise<void>;
  onRetryTranscriptCorrection?(): Promise<CorrectionRetryReceipt | void>;
  onRenameSpeaker?(speakerId: string, speakerLabel: string): Promise<void>;
  onCreateMixedAudio?(signal?: AbortSignal): Promise<MeetingAudioDerivedAsset>;
  onRefresh?(): Promise<void> | void;
}

export type SaveDocument = NonNullable<ReviewWorkspaceProps["onSaveDocument"]>;
