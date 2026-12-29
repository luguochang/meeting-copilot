import {
  type ActionItemProjection,
  type ApproachCard,
  type ApproachReview,
  type DecisionCandidate,
  type EvidenceSpan,
  type FormalAiProvenance,
  type MeetingFactStatus,
  type ReviewJob,
  type RiskProjection,
} from "../../domain/events";
import { parseDocumentSources } from "../sourceEvidence";
import {
  ContractError,
  first,
  optionalBoolean,
  optionalNumber,
  optionalRecord,
  optionalString,
  strings,
  type JsonRecord,
} from "./common";

function evidenceSegmentIds(item: JsonRecord): string[] {
  const direct = strings(first(item, "evidence_segment_ids", "evidenceSegmentIds"));
  if (direct.length) return direct;
  const spans = first(item, "evidence_spans", "evidenceSpans");
  if (!Array.isArray(spans)) return [];
  return spans.flatMap((span) => {
    const value = optionalRecord(span);
    const segmentId = value ? optionalString(first(value, "segment_id", "segmentId")) : null;
    return segmentId ? [segmentId] : [];
  });
}

function parseEvidenceSpans(value: unknown): EvidenceSpan[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((span) => {
    const item = optionalRecord(span);
    if (!item) return [];
    const segmentId = optionalString(first(item, "segment_id", "segmentId"));
    const transcriptSeq = optionalNumber(first(item, "transcript_seq", "transcriptSeq"));
    if (!segmentId || transcriptSeq === null) return [];
    return [{
      segmentId,
      transcriptSeq,
      startMs: optionalNumber(first(item, "start_ms", "startMs")),
      endMs: optionalNumber(first(item, "end_ms", "endMs")),
      quote: optionalString(item.quote) ?? "",
    }];
  });
}

function parseMeetingFactStatus(value: unknown): MeetingFactStatus {
  return typeof value === "string" && value.trim() ? value.trim() as MeetingFactStatus : "unknown";
}

export function parseFormalAi(value: unknown): FormalAiProvenance | null {
  const item = optionalRecord(value);
  if (!item || item.source !== "llm_first" || item.llm_called !== true) return null;
  const jobId = optionalString(first(item, "job_id", "jobId"));
  const batchId = optionalString(first(item, "batch_id", "batchId"));
  const provider = optionalString(item.provider);
  const model = optionalString(item.model);
  const evidenceValue = optionalRecord(first(item, "formal_evidence", "evidence"));
  const segmentIds = evidenceValue ? strings(first(evidenceValue, "segment_ids", "segmentIds")) : [];
  if (!jobId || !batchId || !provider || !model || !segmentIds.length) return null;
  return {
    source: "llm_first",
    jobId,
    batchId,
    provider,
    model,
    llmCalled: true,
    evidence: {
      segmentIds,
      quote: optionalString(evidenceValue?.quote) ?? "",
      evidenceHash: optionalString(first(evidenceValue ?? {}, "evidence_hash", "evidenceHash")),
      stateRevision: optionalNumber(first(evidenceValue ?? {}, "state_revision", "stateRevision")),
    },
  };
}

function parseFactBase(value: unknown): {
  id: string;
  text: string;
  status: MeetingFactStatus;
  confidence: number | null;
  evidenceSegmentIds: string[];
  evidenceSpans: EvidenceSpan[];
  sourceEvidence?: NonNullable<DecisionCandidate["sourceEvidence"]>;
  sourceMessageId?: string | null;
  evidenceStatus?: "valid" | "stale" | "unknown";
  updatedAtMs: number;
  version: number;
  firstSeenSeq: number;
  lastUpdatedSeq: number;
  formalAi: FormalAiProvenance | null;
} | null {
  const item = optionalRecord(value);
  if (!item) return null;
  const id = optionalString(first(item, "id", "fact_id", "factId"));
  const text = optionalString(first(item, "text", "statement", "description", "title"));
  if (!id || !text) return null;
  const evidenceSpans = parseEvidenceSpans(first(item, "evidence_spans", "evidenceSpans"));
  return {
    id,
    text,
    status: parseMeetingFactStatus(item.status),
    confidence: optionalNumber(item.confidence),
    evidenceSegmentIds: evidenceSegmentIds(item),
    evidenceSpans,
    sourceEvidence: parseDocumentSources(first(item, "source_evidence", "sourceEvidence")),
    sourceMessageId: optionalString(first(item, "source_message_id", "sourceMessageId")),
    evidenceStatus: item.evidence_status === "valid" || item.evidence_status === "stale" ? item.evidence_status : "unknown",
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
    version: optionalNumber(item.version) ?? 1,
    firstSeenSeq: optionalNumber(first(item, "first_seen_seq", "firstSeenSeq")) ?? 0,
    lastUpdatedSeq: optionalNumber(first(item, "last_updated_seq", "lastUpdatedSeq")) ?? 0,
    formalAi: parseFormalAi(item),
  };
}

export function parseDecisionCandidate(value: unknown): DecisionCandidate | null {
  return parseFactBase(value);
}

export function parseActionItem(value: unknown): ActionItemProjection | null {
  const item = optionalRecord(value);
  const base = parseFactBase(value);
  if (!item || !base) return null;
  return {
    ...base,
    owner: optionalString(first(item, "owner", "owner_name", "ownerName")),
    deadline: optionalString(first(item, "deadline", "due", "due_at", "dueAt")),
  };
}

export function parseRisk(value: unknown): RiskProjection | null {
  const item = optionalRecord(value);
  const base = parseFactBase(value);
  if (!item || !base) return null;
  return { ...base, mitigation: optionalString(first(item, "mitigation", "mitigation_text", "mitigationText")) };
}

export function factValues(source: JsonRecord, snakeKey: string, camelKey: string): unknown[] {
  const value = first(source, snakeKey, camelKey);
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) throw new ContractError(`${snakeKey} must be an array`);
  return value;
}

function parseApproachCard(value: unknown): ApproachCard | null {
  const item = optionalRecord(value);
  if (!item) return null;
  const suggestionText = optionalString(first(item, "suggestion_text", "suggestionText", "text"));
  if (!suggestionText) return null;
  return {
    cardId: optionalString(first(item, "card_id", "cardId", "id")),
    cardType: optionalString(first(item, "card_type", "cardType")) ?? "approach.consideration",
    suggestionText,
    triggerReason: optionalString(first(item, "trigger_reason", "triggerReason")),
    evidenceQuote: optionalString(first(item, "evidence_quote", "evidenceQuote")),
    evidenceSegmentIds: evidenceSegmentIds(item),
    confidence: optionalNumber(item.confidence),
  };
}

function degradedFromReviewJob(job: ReviewJob | undefined): boolean | null {
  return job?.output ? optionalBoolean(job.output.degraded) : null;
}

export function parseApproach(value: unknown, job: ReviewJob | undefined, identityValue?: unknown): ApproachReview {
  const artifact = optionalRecord(value);
  const identity = optionalRecord(identityValue) ?? artifact;
  const jobId = identity ? optionalString(first(identity, "job_id", "jobId")) : null;
  const cardValues = Array.isArray(value)
    ? value
    : artifact && Array.isArray(artifact.cards)
      ? artifact.cards
      : [];
  const cards = cardValues
    .map(parseApproachCard)
    .filter((card): card is ApproachCard => card !== null);
  return {
    cards,
    degraded: (artifact ? optionalBoolean(artifact.degraded) : null)
      ?? (jobId && jobId === job?.id ? degradedFromReviewJob(job) : null),
    jobId,
    createdAtMs: identity ? optionalNumber(first(identity, "created_at_ms", "createdAtMs")) : null,
    updatedAtMs: identity ? optionalNumber(first(identity, "updated_at_ms", "updatedAtMs")) : null,
  };
}
