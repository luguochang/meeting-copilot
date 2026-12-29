import {
  type OpenQuestionProjection,
  type Suggestion,
  type SuggestionFeedback,
  type SuggestionStatus,
  type TopicProjection,
} from "../../domain/events";
import { parseDocumentSources } from "../sourceEvidence";
import {
  ContractError,
  first,
  optionalNumber,
  optionalRecord,
  optionalString,
  record,
  requiredNumber,
  requiredString,
  strings,
} from "./common";
import { parseFormalAi } from "./facts";

function parseSuggestionStatus(value: unknown): SuggestionStatus {
  return value === "draft" || value === "validating" || value === "committed" || value === "rejected" || value === "superseded"
    ? value
    : "draft";
}

function parseFeedback(value: unknown): SuggestionFeedback | null {
  return value === "kept" || value === "ignored" || value === "false_positive" || value === "too_late"
    ? value
    : null;
}

function parseSuggestionContextEvidence(value: unknown, field: string): NonNullable<Suggestion["contextEvidence"]> {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > 16) throw new ContractError(`${field} must be a bounded array`);
  const seen = new Set<string>();
  return value.map((source, index) => {
    const item = record(source, `${field}[${index}]`);
    const segmentId = requiredString(first(item, "segment_id", "segmentId"), `${field}[${index}].segment_id`);
    const revision = requiredNumber(item.revision, `${field}[${index}].revision`);
    if (!Number.isInteger(revision) || revision < 1 || seen.has(segmentId)) {
      throw new ContractError(`${field} requires unique sources with positive integer revisions`);
    }
    seen.add(segmentId);
    return { segmentId, revision, evidenceHash: requiredString(first(item, "evidence_hash", "evidenceHash"), `${field}[${index}].evidence_hash`) };
  });
}

export function parseSuggestion(value: unknown, index: number): Suggestion {
  const item = record(value, `suggestions[${index}]`);
  return {
    suggestionId: requiredString(first(item, "suggestion_id", "suggestionId"), `suggestions[${index}].suggestion_id`),
    meetingId: requiredString(first(item, "meeting_id", "meetingId"), `suggestions[${index}].meeting_id`),
    jobId: optionalString(first(item, "job_id", "jobId")),
    generationId: requiredString(first(item, "generation_id", "generationId"), `suggestions[${index}].generation_id`),
    kind: first(item, "kind") === "answer" ? "answer" : "follow_up",
    questionText: optionalString(first(item, "question_text", "questionText")),
    evidenceSegmentId: requiredString(first(item, "evidence_segment_id", "evidenceSegmentId"), `suggestions[${index}].evidence_segment_id`),
    evidenceTranscriptSeq: requiredNumber(first(item, "evidence_transcript_seq", "evidenceTranscriptSeq"), `suggestions[${index}].evidence_transcript_seq`),
    evidenceHash: optionalString(first(item, "evidence_hash", "evidenceHash")) ?? "",
    stateRevision: optionalNumber(first(item, "state_revision", "stateRevision")) ?? 1,
    sourceEvidence: parseDocumentSources(first(item, "source_evidence", "sourceEvidence")),
    contextEvidence: parseSuggestionContextEvidence(first(item, "context_evidence", "contextEvidence"), `suggestions[${index}].context_evidence`),
    supersedesSuggestionId: optionalString(first(item, "supersedes_suggestion_id", "supersedesSuggestionId")),
    status: parseSuggestionStatus(item.status),
    draftText: optionalString(first(item, "draft_text", "draftText")) ?? "",
    draftSeq: optionalNumber(first(item, "draft_seq", "draftSeq")) ?? 0,
    text: optionalString(item.text),
    finalDraftSeq: optionalNumber(first(item, "final_draft_seq", "finalDraftSeq")),
    runtime: optionalString(item.runtime),
    provider: optionalString(item.provider),
    model: optionalString(item.model),
    ttftMs: optionalNumber(first(item, "ttft_ms", "ttftMs")),
    completedMs: optionalNumber(first(item, "completed_ms", "completedMs")),
    errorClass: optionalString(first(item, "error_class", "errorClass")),
    feedback: parseFeedback(item.feedback),
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
    committedAtMs: optionalNumber(first(item, "committed_at_ms", "committedAtMs")),
    formalAi: parseFormalAi(item),
  };
}

export function parseTopic(value: unknown): TopicProjection | null {
  if (typeof value === "string" && value.trim()) {
    return { id: "current-topic", text: value.trim(), status: "active", evidenceSegmentIds: [], updatedAtMs: null };
  }
  const item = optionalRecord(value);
  if (!item) return null;
  const text = optionalString(first(item, "text", "title", "topic"));
  if (!text) return null;
  const status = item.status;
  return {
    id: optionalString(first(item, "id", "topic_id", "topicId")) ?? "current-topic",
    text,
    status: status === "active" || status === "changed" || status === "expired" ? status : "unknown",
    evidenceSegmentIds: strings(first(item, "evidence_segment_ids", "evidenceSegmentIds")),
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")),
    lastUpdatedSeq: optionalNumber(first(item, "last_updated_seq", "lastUpdatedSeq")) ?? undefined,
    formalAi: parseFormalAi(item),
  };
}

export function parseQuestion(value: unknown, index: number): OpenQuestionProjection | null {
  if (typeof value === "string" && value.trim()) {
    return {
      id: `question-${index}`,
      text: value.trim(),
      status: "open",
      evidenceSegmentIds: [],
      updatedAtMs: null,
      version: 1,
      firstSeenSeq: 0,
      lastUpdatedSeq: 0,
    };
  }
  const item = optionalRecord(value);
  if (!item) return null;
  const text = optionalString(first(item, "text", "question"));
  if (!text) return null;
  const status = item.status;
  return {
    id: optionalString(first(item, "id", "question_id", "questionId")) ?? `question-${index}`,
    text,
    status:
      status === "open" || status === "carried_over" || status === "answered" || status === "expired"
        ? status
        : "unknown",
    evidenceSegmentIds: strings(first(item, "evidence_segment_ids", "evidenceSegmentIds")),
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")),
    version: optionalNumber(item.version) ?? 1,
    firstSeenSeq: optionalNumber(first(item, "first_seen_seq", "firstSeenSeq")) ?? 0,
    lastUpdatedSeq: optionalNumber(first(item, "last_updated_seq", "lastUpdatedSeq")) ?? 0,
    formalAi: parseFormalAi(item),
  };
}
