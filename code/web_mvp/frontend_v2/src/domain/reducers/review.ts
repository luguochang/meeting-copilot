import { parseDocumentSources } from "../../api/sourceEvidence";
import {
  type ActionItemProjection,
  type ApproachCard,
  type DecisionCandidate,
  type EvidenceSpan,
  type MeetingEvent,
  type MeetingFact,
  type MeetingFactKind,
  type MeetingFactStatus,
  type MeetingSnapshot,
  type MeetingViewState,
  type ReviewJobKind,
  type RiskProjection,
} from "../events";
import { asRecord, booleanValue, formalAiFromPayload, numberValue, stringArray, stringValue } from "./fields";

function factStatus(value: unknown): MeetingFactStatus {
  return typeof value === "string" && value.trim() ? value.trim() as MeetingFactStatus : "unknown";
}

function eventEvidenceSpans(value: Record<string, unknown>): EvidenceSpan[] {
  const spans = value.evidence_spans ?? value.evidenceSpans;
  if (!Array.isArray(spans)) return [];
  return spans.flatMap((span) => {
    const item = asRecord(span);
    const segmentId = item ? stringValue(item, "segment_id", "segmentId") : null;
    const transcriptSeq = item ? numberValue(item, "transcript_seq", "transcriptSeq") : null;
    if (!segmentId || transcriptSeq === null) return [];
    return [{
      segmentId,
      transcriptSeq,
      startMs: item ? numberValue(item, "start_ms", "startMs") : null,
      endMs: item ? numberValue(item, "end_ms", "endMs") : null,
      quote: item ? stringValue(item, "quote") ?? "" : "",
    }];
  });
}

export function eventFact(event: MeetingEvent, kind: MeetingFactKind): MeetingFact | null {
  const key = kind === "decision" ? "decision" : kind === "action_item" ? "action_item" : "risk";
  const value = asRecord(event.payload[key]) ?? event.payload;
  const id = stringValue(value, "id", "fact_id", "factId") ?? event.aggregateId;
  const text = stringValue(value, "text", "statement", "description", "title");
  if (!id || !text) return null;
  const evidenceSpans = eventEvidenceSpans(value);
  const directEvidence = stringArray(value.evidence_segment_ids ?? value.evidenceSegmentIds);
  const base = {
    id,
    text,
    status: factStatus(value.status),
    confidence: numberValue(value, "confidence"),
    evidenceSegmentIds: directEvidence.length
      ? directEvidence
      : evidenceSpans.map((span) => span.segmentId),
    evidenceSpans,
    sourceEvidence: parseDocumentSources(value.source_evidence ?? value.sourceEvidence),
    sourceMessageId: stringValue(value, "source_message_id", "sourceMessageId"),
    evidenceStatus: value.evidence_status === "valid" || value.evidence_status === "stale" ? value.evidence_status : "unknown",
    updatedAtMs: numberValue(value, "updated_at_ms", "updatedAtMs") ?? event.occurredAtMs,
    formalAi: formalAiFromPayload(event.payload),
  };
  if (kind === "decision") return base as DecisionCandidate;
  if (kind === "action_item") {
    return {
      ...base,
      owner: stringValue(value, "owner", "owner_name", "ownerName"),
      deadline: stringValue(value, "deadline", "due", "due_at", "dueAt"),
    } as ActionItemProjection;
  }
  return {
    ...base,
    mitigation: stringValue(value, "mitigation", "mitigation_text", "mitigationText"),
  } as RiskProjection;
}

function mergeFact<T extends MeetingFact>(existing: T | undefined, incoming: T): T {
  if (!existing || incoming.updatedAtMs >= existing.updatedAtMs) return incoming;
  return existing;
}

export function mergeFacts<T extends MeetingFact>(current: T[], incoming: T[]): T[] {
  const byId = new Map(current.map((item) => [item.id, item]));
  for (const item of incoming) byId.set(item.id, mergeFact(byId.get(item.id) as T | undefined, item));
  return [...byId.values()].sort((a, b) => a.updatedAtMs - b.updatedAtMs || a.id.localeCompare(b.id));
}

export function updateFactStatus(state: MeetingViewState, factType: MeetingFactKind, factId: string, status: MeetingFactStatus): MeetingViewState {
  const update = <T extends MeetingFact>(items: T[]) => items.map((item) => item.id === factId ? { ...item, status } : item);
  if (factType === "decision") return { ...state, decisionCandidates: update(state.decisionCandidates) };
  if (factType === "action_item") return { ...state, actionItems: update(state.actionItems) };
  return { ...state, risks: update(state.risks) };
}

function eventMinutes(event: MeetingEvent): MeetingSnapshot["minutes"] {
  const value = asRecord(event.payload.minutes) ?? event.payload;
  const markdown = stringValue(value, "markdown", "minutes_md", "minutesMd");
  if (!markdown) return null;
  const status = value.status;
  return {
    meetingId: stringValue(value, "meeting_id", "meetingId") ?? event.meetingId,
    jobId: stringValue(value, "job_id", "jobId") ?? event.causationId ?? "",
    version: numberValue(value, "version") ?? 1,
    status: status === "ready" || status === "degraded" ? status : "unknown",
    markdown,
    structured: asRecord(value.structured),
    createdAtMs: numberValue(value, "created_at_ms", "createdAtMs") ?? event.occurredAtMs,
    updatedAtMs: numberValue(value, "updated_at_ms", "updatedAtMs") ?? event.occurredAtMs,
  };
}

function approachEvidenceIds(value: Record<string, unknown>): string[] {
  const direct = stringArray(value.evidence_segment_ids ?? value.evidenceSegmentIds);
  if (direct.length) return direct;
  const spans = value.evidence_spans ?? value.evidenceSpans;
  if (!Array.isArray(spans)) return [];
  return spans.flatMap((span) => {
    const item = asRecord(span);
    const segmentId = item ? stringValue(item, "segment_id", "segmentId") : null;
    return segmentId ? [segmentId] : [];
  });
}

function eventApproach(event: MeetingEvent): MeetingSnapshot["approach"] | null {
  const value = asRecord(event.payload.approach) ?? event.payload;
  const cardValues = Array.isArray(value.cards)
    ? value.cards
    : Array.isArray(event.payload.approach_cards)
      ? event.payload.approach_cards
      : null;
  if (!cardValues) return null;
  const cards = cardValues.flatMap((card): ApproachCard[] => {
    const item = asRecord(card);
    const suggestionText = item ? stringValue(item, "suggestion_text", "suggestionText", "text") : null;
    if (!item || !suggestionText) return [];
    return [{
      cardId: stringValue(item, "card_id", "cardId", "id"),
      cardType: stringValue(item, "card_type", "cardType") ?? "approach.consideration",
      suggestionText,
      triggerReason: stringValue(item, "trigger_reason", "triggerReason"),
      evidenceQuote: stringValue(item, "evidence_quote", "evidenceQuote"),
      evidenceSegmentIds: approachEvidenceIds(item),
      confidence: numberValue(item, "confidence"),
    }];
  });
  return {
    cards,
    degraded: booleanValue(value, "degraded"),
    updatedAtMs: numberValue(value, "updated_at_ms", "updatedAtMs") ?? event.occurredAtMs,
    jobId: stringValue(value, "job_id", "jobId") ?? event.causationId,
    createdAtMs: numberValue(value, "created_at_ms", "createdAtMs"),
  };
}

function completeReviewJob(state: MeetingViewState, kind: ReviewJobKind, event: MeetingEvent): MeetingViewState {
  const current = state.reviewJobs[kind];
  // An artifact ready event does not establish the identified task's outcome.
  // Snapshots retain the durable task status, including a cancelled late writer.
  if (current?.id) return state;
  return {
    ...state,
    reviewJobs: {
      ...state.reviewJobs,
      [kind]: {
        id: current?.id ?? event.causationId,
        meetingId: event.meetingId,
        kind,
        status: "succeeded",
        attempts: current?.attempts ?? 0,
        maxAttempts: current?.maxAttempts ?? null,
        errorClass: null,
        output: current?.output ?? event.payload,
        updatedAtMs: event.occurredAtMs,
        completedAtMs: event.occurredAtMs,
      },
    },
  };
}

export function invalidateReview(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const kind = stringValue(event.payload, "document_kind");
  if (kind === "minutes" || kind === "decisions" || kind === "action_items" || kind === "risks" || kind === "transcript") {
    const current = next.documents?.[kind];
    const revision = numberValue(event.payload, "revision");
    if (current && revision !== null && revision >= current.revision) {
      return { ...next, documents: { ...next.documents, [kind]: {
        ...current, revision, dirtyState: "stale", updatedAtMs: event.occurredAtMs,
      } } };
    }
  }
  return next;
}

export function applyMinutes(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const minutes = eventMinutes(event);
  return completeReviewJob(minutes ? { ...next, minutes } : next, "minutes", event);
}

export function applyApproach(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const approach = eventApproach(event);
  return completeReviewJob(approach ? { ...next, approach } : next, "approach", event);
}

export function applyIndex(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  return completeReviewJob(next, "index", event);
}
