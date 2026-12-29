import { parseDocumentSources } from "../../api/sourceEvidence";
import { type MeetingEvent, type MeetingViewState, type Suggestion } from "../events";
import { asRecord, formalAiFromPayload, numberValue, stringValue } from "./fields";

function mergeSuggestion(
  existing: Suggestion | undefined,
  incoming: Suggestion,
  authoritative = false,
): Suggestion {
  if (!existing) return incoming;
  // A reconnect snapshot can invalidate a committed answer without replaying
  // the superseded event. Retain the readable historical body while accepting
  // this one-way state change; ordinary late drafts still cannot reopen it.
  if (existing.generationId === incoming.generationId && existing.status === "committed"
    && incoming.status === "superseded" && (authoritative || (
      incoming.stateRevision >= existing.stateRevision && incoming.updatedAtMs >= existing.updatedAtMs
    ))) {
    return { ...existing, ...incoming, kind: existing.kind ?? incoming.kind,
      questionText: existing.questionText ?? incoming.questionText,
      text: existing.text ?? incoming.text, draftText: existing.draftText || incoming.draftText,
      formalAi: incoming.formalAi ?? existing.formalAi, feedback: incoming.feedback ?? existing.feedback };
  }
  if (authoritative) {
    return { ...existing, ...incoming, feedback: incoming.feedback ?? existing.feedback };
  }

  if (incoming.generationId !== existing.generationId) {
    if (incoming.stateRevision <= existing.stateRevision) return existing;
    return incoming;
  }

  if (incoming.stateRevision < existing.stateRevision) return existing;
  const existingTerminal = ["committed", "rejected", "superseded"].includes(existing.status);
  const incomingTerminal = ["committed", "rejected", "superseded"].includes(incoming.status);
  if (existingTerminal) {
    return incomingTerminal && incoming.status === existing.status
      ? { ...existing, feedback: incoming.feedback ?? existing.feedback }
      : existing;
  }
  if (!incomingTerminal && incoming.draftSeq <= existing.draftSeq) return existing;
  if (incomingTerminal && (incoming.finalDraftSeq ?? incoming.draftSeq) < existing.draftSeq) return existing;
  return { ...existing, ...incoming, feedback: incoming.feedback ?? existing.feedback };
}

export function mergeSuggestions(
  current: Suggestion[],
  incoming: Suggestion[],
  authoritative = false,
): Suggestion[] {
  const byId = new Map(current.map((item) => [item.suggestionId, item]));
  for (const item of incoming) {
    byId.set(item.suggestionId, mergeSuggestion(byId.get(item.suggestionId), item, authoritative));
  }
  return [...byId.values()].sort((a, b) => {
    if (a.evidenceTranscriptSeq !== b.evidenceTranscriptSeq) {
      return a.evidenceTranscriptSeq - b.evidenceTranscriptSeq;
    }
    return a.createdAtMs - b.createdAtMs;
  });
}

function suggestionStatus(event: MeetingEvent, value: Record<string, unknown>): Suggestion["status"] {
  if (event.type === "suggestion.committed" || event.type === "suggestion.evidence.remapped") {
    return "committed";
  }
  if (event.type === "suggestion.superseded") return "superseded";
  if (event.type === "suggestion.draft.started" || event.type === "suggestion.draft.delta") return "draft";
  const status = value.status;
  return status === "draft" || status === "validating" || status === "committed" ||
    status === "rejected" || status === "superseded"
    ? status
    : "draft";
}

function readContextEvidence(contextValue: unknown) {
  const contextEvidence: NonNullable<Suggestion["contextEvidence"]> = [];
  if (Array.isArray(contextValue)) {
    for (const raw of contextValue.slice(0, 16)) {
      const source = asRecord(raw);
      if (!source) continue;
      const segmentId = stringValue(source, "segment_id", "segmentId");
      const evidenceHash = stringValue(source, "evidence_hash", "evidenceHash");
      const revision = numberValue(source, "revision");
      if (segmentId && evidenceHash && revision !== null && Number.isInteger(revision) && revision > 0
        && !contextEvidence.some((item) => item.segmentId === segmentId)) {
        contextEvidence.push({ segmentId, evidenceHash, revision });
      }
    }
  }
  return contextEvidence;
}

function eventSuggestion(event: MeetingEvent): Suggestion | null {
  const value = asRecord(event.payload.suggestion) ?? event.payload;
  const suggestionId = stringValue(value, "suggestion_id", "suggestionId") ?? event.aggregateId;
  const generationId = stringValue(value, "generation_id", "generationId") ?? event.correlationId;
  const evidenceSegmentId = stringValue(value, "evidence_segment_id", "evidenceSegmentId");
  const evidenceTranscriptSeq = numberValue(value, "evidence_transcript_seq", "evidenceTranscriptSeq");
  if (!suggestionId || !generationId || !evidenceSegmentId || evidenceTranscriptSeq === null) return null;

  const status = suggestionStatus(event, value);
  const draftSeq = numberValue(value, "draft_seq", "draftSeq") ?? 0;
  const text = stringValue(value, "text");
  if (status === "committed" && !text) return null;
  const feedback = value.feedback;
  const contextValue = value.context_evidence ?? value.contextEvidence;
  const contextEvidence = readContextEvidence(contextValue);
  return {
    suggestionId,
    meetingId: stringValue(value, "meeting_id", "meetingId") ?? event.meetingId,
    jobId: stringValue(value, "job_id", "jobId") ?? event.causationId,
    generationId,
    kind: value.kind === "answer" ? "answer" : "follow_up",
    questionText: stringValue(value, "question_text", "questionText"),
    evidenceSegmentId,
    evidenceTranscriptSeq,
    evidenceHash: stringValue(value, "evidence_hash", "evidenceHash") ?? "",
    stateRevision: numberValue(value, "state_revision", "stateRevision") ?? 1,
    ...("source_evidence" in value || "sourceEvidence" in value ? { sourceEvidence: parseDocumentSources(value.source_evidence ?? value.sourceEvidence) } : {}),
    ...(Array.isArray(contextValue) ? { contextEvidence } : {}),
    ...("supersedes_suggestion_id" in value || "supersedesSuggestionId" in value
      ? { supersedesSuggestionId: stringValue(value, "supersedes_suggestion_id", "supersedesSuggestionId") } : {}),
    status,
    draftText: stringValue(value, "draft_text", "draftText") ?? "",
    draftSeq,
    text,
    finalDraftSeq: numberValue(value, "final_draft_seq", "finalDraftSeq"),
    runtime: stringValue(value, "runtime"),
    provider: stringValue(value, "provider"),
    model: stringValue(value, "model"),
    ttftMs: numberValue(value, "ttft_ms", "ttftMs"),
    completedMs: numberValue(value, "completed_ms", "completedMs"),
    errorClass: stringValue(value, "error_class", "errorClass"),
    feedback: feedback === "kept" || feedback === "ignored" || feedback === "false_positive" || feedback === "too_late"
      ? feedback
      : null,
    createdAtMs: numberValue(value, "created_at_ms", "createdAtMs") ?? event.occurredAtMs,
    updatedAtMs: numberValue(value, "updated_at_ms", "updatedAtMs") ?? event.occurredAtMs,
    committedAtMs: numberValue(value, "committed_at_ms", "committedAtMs"),
    formalAi: formalAiFromPayload(event.payload),
  };
}

function feedbackFromEvent(event: MeetingEvent): { suggestionId: string; feedback: Suggestion["feedback"] } | null {
  const value = asRecord(event.payload.suggestion) ?? event.payload;
  const suggestionId = stringValue(value, "suggestion_id", "suggestionId") ?? event.aggregateId;
  const feedback = value.feedback;
  if (!suggestionId || (feedback !== "kept" && feedback !== "ignored" &&
      feedback !== "false_positive" && feedback !== "too_late")) return null;
  return { suggestionId, feedback };
}

export function applySuggestion(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const suggestion = eventSuggestion(event);
  if (suggestion) {
    const authoritative = event.type === "suggestion.superseded" ||
      event.type === "suggestion.evidence.remapped";
    const linkedAnswerId = next.followUp?.answerId;
    const invalidatesLinkedCoach = suggestion.kind === "answer" && Boolean(
      linkedAnswerId && (
        (suggestion.status === "superseded" && suggestion.suggestionId === linkedAnswerId) ||
        (suggestion.status !== "superseded" && suggestion.suggestionId !== linkedAnswerId)
      ),
    );
    return {
      ...next,
      suggestions: mergeSuggestions(next.suggestions, [suggestion], authoritative),
      followUp: invalidatesLinkedCoach ? null : next.followUp,
      coachDecision: invalidatesLinkedCoach ? null : next.coachDecision,
    };
  }
  return next;
}

export function applyFeedback(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const feedback = feedbackFromEvent(event);
  if (feedback) {
    return {
      ...next,
      suggestions: next.suggestions.map((item) => item.suggestionId === feedback.suggestionId
        ? { ...item, feedback: feedback.feedback }
        : item),
    };
  }
  return next;
}
