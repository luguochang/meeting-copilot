import {
  isFormalLlmFirstPayload,
  type ActionItemProjection,
  type DecisionCandidate,
  type MeetingEvent,
  type MeetingViewState,
  type OpenQuestionProjection,
  type RecentContextEntry,
  type RiskProjection,
  type TopicProjection,
} from "../events";
import { asRecord, formalAiFromPayload, normalizedHistoryText, numberValue, stringValue } from "./fields";
import { eventFact, mergeFacts } from "./review";

function eventTopic(event: MeetingEvent): TopicProjection | null {
  const value = asRecord(event.payload.topic) ?? event.payload;
  const provenance = isFormalLlmFirstPayload(event.payload) ? event.payload : value;
  const text = stringValue(value, "text", "title", "topic");
  if (!text) return null;
  const evidence = value.evidence_segment_ids ?? value.evidenceSegmentIds;
  return {
    id: stringValue(value, "id", "topic_id", "topicId") ?? event.aggregateId,
    text,
    status: value.status === "active" || value.status === "changed" || value.status === "expired"
      ? value.status
      : "unknown",
    evidenceSegmentIds: Array.isArray(evidence) ? evidence.filter((item): item is string => typeof item === "string") : [],
    updatedAtMs: numberValue(value, "updated_at_ms", "updatedAtMs") ?? event.occurredAtMs,
    lastUpdatedSeq: numberValue(value, "last_updated_seq", "lastUpdatedSeq") ?? undefined,
    formalAi: formalAiFromPayload(provenance),
  };
}

function eventQuestion(event: MeetingEvent): OpenQuestionProjection | null {
  const value = asRecord(event.payload.question) ?? event.payload;
  const provenance = isFormalLlmFirstPayload(event.payload) ? event.payload : value;
  const text = stringValue(value, "text", "question");
  if (!text) return null;
  const status = value.status;
  const evidence = value.evidence_segment_ids ?? value.evidenceSegmentIds;
  return {
    id: stringValue(value, "id", "question_id", "questionId") ?? event.aggregateId,
    text,
    status:
      status === "open" || status === "carried_over" || status === "answered" || status === "expired"
        ? status
        : "unknown",
    evidenceSegmentIds: Array.isArray(evidence) ? evidence.filter((item): item is string => typeof item === "string") : [],
    updatedAtMs: numberValue(value, "updated_at_ms", "updatedAtMs") ?? event.occurredAtMs,
    formalAi: formalAiFromPayload(provenance),
  };
}

export function mergeRecentContextHistory(current: RecentContextEntry[], incoming: RecentContextEntry[]): RecentContextEntry[] {
  const byKey = new Map<string, RecentContextEntry>();
  for (const item of [...current, ...incoming].sort((left, right) => left.updatedAtMs - right.updatedAtMs)) {
    const key = normalizedHistoryText(item.kind, item.title, item.summary);
    const existing = byKey.get(key);
    if (!existing || item.updatedAtMs >= existing.updatedAtMs) byKey.set(key, item);
  }
  return [...byKey.values()]
    .sort((left, right) => left.updatedAtMs - right.updatedAtMs || left.contextId.localeCompare(right.contextId))
    .slice(-10);
}

function recentContextEntryFromEvent(event: MeetingEvent): RecentContextEntry | null {
  if (event.type === "meeting.topic.updated") {
    const topic = eventTopic(event);
    if (!topic) return null;
    const value = asRecord(event.payload.topic) ?? event.payload;
    const evidence = asRecord(value.evidence);
    return {
      contextId: event.eventId,
      kind: "topic",
      title: topic.text,
      summary: stringValue(event.payload, "summary") ?? (evidence ? stringValue(evidence, "summary") : null),
      updatedAtMs: topic.updatedAtMs ?? event.occurredAtMs,
      evidenceSegmentIds: topic.evidenceSegmentIds,
      formalAi: topic.formalAi,
    };
  }
  if (event.type === "meeting.decision.updated") {
    const decision = eventFact(event, "decision") as DecisionCandidate | null;
    return decision ? {
      contextId: event.eventId,
      kind: "decision",
      title: decision.text,
      summary: null,
      updatedAtMs: decision.updatedAtMs,
      evidenceSegmentIds: decision.evidenceSegmentIds,
      formalAi: decision.formalAi,
    } : null;
  }
  if (event.type === "meeting.open_question.updated") {
    const question = eventQuestion(event);
    return question ? {
      contextId: event.eventId,
      kind: "question",
      title: question.text,
      summary: null,
      updatedAtMs: question.updatedAtMs ?? event.occurredAtMs,
      evidenceSegmentIds: question.evidenceSegmentIds,
      formalAi: question.formalAi,
    } : null;
  }
  return null;
}

export function applyTopic(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const topic = eventTopic(event);
  const recentContext = recentContextEntryFromEvent(event);
  return {
    ...next,
    currentTopic: topic,
    recentContextHistory: recentContext
      ? mergeRecentContextHistory(next.recentContextHistory, [recentContext])
      : next.recentContextHistory,
  };
}

export function applyQuestion(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const question = eventQuestion(event);
  if (question) {
    const questions = new Map(next.openQuestions.map((item) => [item.id, item]));
    questions.set(question.id, question);
    const recentContext = recentContextEntryFromEvent(event);
    return {
      ...next,
      openQuestions: [...questions.values()],
      recentContextHistory: recentContext
        ? mergeRecentContextHistory(next.recentContextHistory, [recentContext])
        : next.recentContextHistory,
    };
  }
  return next;
}

export function applyFact(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const kind = event.type === "meeting.decision.updated"
    ? "decision"
    : event.type === "meeting.action_item.updated"
      ? "action_item"
      : "risk";
  const fact = eventFact(event, kind);
  if (fact) {
    const recentContext = kind === "decision" ? recentContextEntryFromEvent(event) : null;
    return kind === "decision"
      ? {
        ...next,
        decisionCandidates: mergeFacts(next.decisionCandidates, [fact as DecisionCandidate]),
        recentContextHistory: recentContext
          ? mergeRecentContextHistory(next.recentContextHistory, [recentContext])
          : next.recentContextHistory,
      }
      : kind === "action_item"
        ? { ...next, actionItems: mergeFacts(next.actionItems, [fact as ActionItemProjection]) }
        : { ...next, risks: mergeFacts(next.risks, [fact as RiskProjection]) };
  }
  return next;
}
