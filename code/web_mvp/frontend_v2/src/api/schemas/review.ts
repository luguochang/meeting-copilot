import {
  type ImportJob,
  type ImportJobStage,
  type MeetingTitleSource,
  type MinutesArtifact,
  type ReviewDocument,
  type ReviewDocumentKind,
  type ReviewDocumentRevision,
  type ReviewDocumentSource,
  type ReviewDocuments,
  type ReviewJob,
  type ReviewJobKind,
  type ReviewJobs,
} from "../../domain/events";
import {
  ContractError,
  boundedProgress,
  first,
  optionalBoolean,
  optionalNumber,
  optionalRecord,
  optionalString,
  record,
} from "./common";

function parseReviewJobStatus(value: unknown): ReviewJob["status"] {
  return value === "pending" || value === "running" || value === "retry_wait" ||
    value === "succeeded" || value === "failed" || value === "cancelled"
    ? value
    : "unknown";
}

function parseReviewJob(value: unknown, kind: ReviewJobKind, meetingId: string): ReviewJob | null {
  const item = optionalRecord(value);
  if (!item) return null;
  return {
    id: optionalString(first(item, "id", "job_id", "jobId")),
    meetingId: optionalString(first(item, "meeting_id", "meetingId")) ?? meetingId,
    kind,
    status: parseReviewJobStatus(item.status),
    attempts: optionalNumber(item.attempts) ?? 0,
    maxAttempts: optionalNumber(first(item, "max_attempts", "maxAttempts")),
    errorClass: optionalString(first(item, "error_class", "errorClass", "error")),
    errorMessage: optionalString(first(item, "error_message", "errorMessage", "message")),
    retryable: optionalBoolean(item.retryable) ?? ["failed", "cancelled"].includes(String(item.status ?? "")),
    output: optionalRecord(item.output),
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")),
    completedAtMs: optionalNumber(first(item, "completed_at_ms", "completedAtMs")),
  };
}

function parseDocumentKind(value: unknown): ReviewDocumentKind | null {
  if (value === "review" || value === "review_document") return "minutes";
  if (value === "actions") return "action_items";
  return value === "minutes" || value === "decisions" || value === "action_items" ||
    value === "risks" || value === "transcript"
    ? value
    : null;
}

function parseDocumentSource(value: unknown, userVersion = 0): ReviewDocumentSource {
  if (value === "ai_generated" || value === "user_final") return value;
  return userVersion > 0 ? "user_final" : "unknown";
}

export function parseReviewDocument(
  value: unknown,
  fallbackKind?: ReviewDocumentKind,
  fallbackMeetingId = "",
): ReviewDocument {
  const item = record(value, "document");
  const kind = parseDocumentKind(first(item, "document_kind", "documentKind", "kind")) ?? fallbackKind;
  if (!kind) throw new ContractError("document_kind is unsupported");
  const aiGenerated = optionalRecord(first(item, "ai_generated", "aiGenerated"));
  const userFinal = optionalRecord(first(item, "user_final", "userFinal"));
  const aiVersion = optionalNumber(first(item, "ai_version", "aiVersion"))
    ?? optionalNumber(aiGenerated?.version)
    ?? 0;
  const userVersion = optionalNumber(first(item, "user_version", "userVersion"))
    ?? optionalNumber(userFinal?.version)
    ?? 0;
  const userModified = optionalBoolean(first(userFinal ?? {}, "modified")) ?? false;
  const userContent = userFinal ? first(userFinal, "content", "content_json", "contentJson") : undefined;
  const aiContent = aiGenerated ? first(aiGenerated, "content", "content_json", "contentJson") : undefined;
  const selectUserFinal = userModified || (userVersion > 0 && aiVersion === 0);
  const selectedVersion = selectUserFinal ? userFinal : aiGenerated;
  return {
    documentId: optionalString(first(item, "id", "document_id", "documentId")),
    meetingId: optionalString(first(item, "meeting_id", "meetingId")) ?? fallbackMeetingId,
    kind,
    revision: optionalNumber(item.revision) ?? 0,
    sourceRevision: optionalNumber(first(selectedVersion ?? {}, "source_transcript_revision", "sourceTranscriptRevision"))
      ?? optionalNumber(first(item, "source_transcript_revision", "sourceTranscriptRevision", "source_revision", "sourceRevision")),
    contentJson: (selectUserFinal ? userContent ?? aiContent : aiContent ?? userContent) ?? first(item, "content_json", "contentJson", "content") ?? {},
    aiVersion,
    userVersion,
    source: selectUserFinal
      ? "user_final"
      : aiVersion > 0
        ? "ai_generated"
        : parseDocumentSource(first(item, "version_source", "versionSource", "source", "author"), userVersion),
    dirtyState: optionalString(first(item, "dirty_state", "dirtyState")),
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
  };
}

export function parseReviewDocuments(value: unknown, meetingId: string): ReviewDocuments {
  const documents: ReviewDocuments = {};
  if (Array.isArray(value)) {
    for (const entry of value) {
      try {
        const document = parseReviewDocument(entry, undefined, meetingId);
        documents[document.kind] = document;
      } catch (error) {
        if (!(error instanceof ContractError)) throw error;
      }
    }
    return documents;
  }
  const source = optionalRecord(value);
  if (!source) return documents;
  for (const [rawKind, entry] of Object.entries(source)) {
    const kind = parseDocumentKind(rawKind);
    if (!kind || !optionalRecord(entry)) continue;
    documents[kind] = parseReviewDocument(entry, kind, meetingId);
  }
  return documents;
}

function parseImportStage(value: unknown): ImportJobStage {
  const aliases: Record<string, ImportJobStage> = {
    upload: "reading",
    uploading: "reading",
    converting: "normalizing",
    conversion: "normalizing",
    asr: "transcribing",
    transcription: "transcribing",
    correction: "correcting",
    minutes: "reviewing",
    approach: "reviewing",
    done: "completed",
    succeeded: "completed",
  };
  const raw = typeof value === "string" ? value.trim().toLowerCase() : "";
  if (raw === "reading" || raw === "normalizing" || raw === "transcribing" ||
      raw === "correcting" || raw === "reviewing" || raw === "completed") return raw;
  return aliases[raw] ?? "unknown";
}

export function parseImportJob(value: unknown): ImportJob | null {
  const item = optionalRecord(value);
  if (!item) return null;
  return {
    sourceAvailable: optionalBoolean(item.source_available) ?? undefined,
    id: optionalString(first(item, "id", "job_id", "jobId")),
    meetingId: optionalString(first(item, "meeting_id", "meetingId")),
    status: item.status === "deferred" ? "deferred" : parseReviewJobStatus(item.status),
    stage: parseImportStage(first(item, "stage", "current_stage", "currentStage", "kind")),
    progress: boundedProgress(first(item, "progress", "progress_percent", "progressPercent")),
    errorClass: optionalString(first(item, "error_class", "errorClass")),
    errorMessage: optionalString(first(item, "error_message", "errorMessage", "message")),
    retryable: optionalBoolean(item.retryable) ?? item.status === "failed",
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")),
  };
}

export function parseReviewDocumentRevisions(value: unknown): ReviewDocumentRevision[] {
  const source = Array.isArray(value) ? value : optionalRecord(value)?.revisions;
  if (!Array.isArray(source)) throw new ContractError("revisions must be an array");
  return source.flatMap((entry) => {
    const item = optionalRecord(entry);
    if (!item) return [];
    const revision = optionalNumber(item.revision);
    if (revision === null) return [];
    const author = optionalString(item.author) ?? "unknown";
    return [{
      revision,
      author,
      source: parseDocumentSource(first(item, "version_kind", "versionKind", "version_source", "versionSource", "source", "author")),
      contentJson: first(item, "content_json", "contentJson", "content") ?? null,
      patch: item.patch ?? null,
      createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    }];
  });
}

export function parseTitleSource(value: unknown): MeetingTitleSource {
  return value === "user" || value === "ai" || value === "import" || value === "fallback"
    ? value
    : "unknown";
}

export function parseReviewJobs(value: unknown, meetingId: string): ReviewJobs {
  const source = optionalRecord(value);
  if (!source) return {};
  const jobs: ReviewJobs = {};
  for (const kind of ["minutes", "approach", "index"] as const) {
    const parsed = parseReviewJob(source[kind], kind, meetingId);
    if (parsed) jobs[kind] = parsed;
  }
  return jobs;
}

export function parseMinutes(value: unknown): MinutesArtifact | null {
  const item = optionalRecord(value);
  if (!item) return null;
  const markdown = optionalString(first(item, "markdown", "minutes_md", "minutesMd"));
  if (!markdown) return null;
  const status = item.status;
  return {
    meetingId: optionalString(first(item, "meeting_id", "meetingId")) ?? "",
    jobId: optionalString(first(item, "job_id", "jobId")) ?? "",
    version: optionalNumber(item.version) ?? 1,
    status: status === "ready" || status === "degraded" ? status : "unknown",
    markdown,
    structured: optionalRecord(item.structured),
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
  };
}
