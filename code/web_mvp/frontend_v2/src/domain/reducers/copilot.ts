import { parseDocumentSources } from "../../api/sourceEvidence";
import { parseCoachAgentMetrics } from "../coachAgentMetrics";
import { parseCoachUiRenderReceipt } from "../coachUiRenderReceipt";
import { parseContributionFields } from "../contribution";
import {
  isCoachInterventionProjection,
  type CoachDecisionProjection,
  type CoachHistoryEntry,
  type FollowUpProjection,
  type MeetingEvent,
  type MeetingViewState,
  type PiCoachingPackage,
} from "../events";
import {
  asRecord,
  formalAiFromPayload,
  normalizedHistoryText,
  numberValue,
  stringArray,
  stringValue,
} from "./fields";

function eventPiCoachingPackage(value: unknown): PiCoachingPackage | null {
  const item = asRecord(value);
  if (!item) return null;
  const headline = stringValue(item, "headline");
  const questionIntent = stringValue(item, "question_intent", "questionIntent");
  const coreJudgement = stringValue(item, "core_judgement", "coreJudgement");
  const whyItMatters = stringValue(item, "why_it_matters", "whyItMatters");
  const sayThisAddition = stringValue(item, "say_this_addition", "sayThisAddition");
  const confidence = numberValue(item, "confidence");
  const followUpsRaw = item.likely_follow_ups ?? item.likelyFollowUps;
  const refsRaw = item.evidence_refs ?? item.evidenceRefs;
  if (!headline || !questionIntent || !coreJudgement || !whyItMatters || !sayThisAddition
    || confidence === null || confidence < 0 || confidence > 1
    || !Array.isArray(followUpsRaw) || !Array.isArray(refsRaw)) return null;
  const likelyFollowUps = followUpsRaw.flatMap((value) => {
    const followUp = asRecord(value);
    if (!followUp) return [];
    const question = stringValue(followUp, "question");
    const answerAngle = stringValue(followUp, "answer_angle", "answerAngle");
    return question && answerAngle ? [{ question, answerAngle }] : [];
  }).slice(0, 2);
  const evidenceRefs = refsRaw.flatMap((value) => {
    const ref = asRecord(value);
    if (!ref) return [];
    const segmentId = stringValue(ref, "segment_id", "segmentId");
    const quote = stringValue(ref, "quote");
    return segmentId && quote ? [{ segmentId, quote }] : [];
  }).slice(0, 12);
  if (!evidenceRefs.length) return null;
  return {
    headline,
    questionIntent,
    coreJudgement,
    whyItMatters,
    sayThisAddition,
    missingPoints: stringArray(item.missing_points ?? item.missingPoints).slice(0, 3),
    constraints: stringArray(item.constraints).slice(0, 3),
    risks: stringArray(item.risks).slice(0, 3),
    nextActions: stringArray(item.next_actions ?? item.nextActions).slice(0, 3),
    likelyFollowUps,
    evidenceRefs,
    confidence,
  };
}

function coachProvenance(metadata: Record<string, unknown>): Partial<FollowUpProjection> {
  const originValue = stringValue(metadata, "origin");
  const origin = originValue === "pi" || originValue === "local_reflex" ||
    originValue === "direct_intelligence" || originValue === "direct_fallback"
    ? originValue
    : null;
  const localReflexKindValue = stringValue(metadata, "local_reflex_kind", "localReflexKind");
  const localReflexKind = localReflexKindValue === "missing_next_step" ||
    localReflexKindValue === "communication_clarity" || localReflexKindValue === "strong_objection"
    ? localReflexKindValue
    : null;
  const statusValue = stringValue(metadata, "status");
  const status = statusValue === "intervention" || statusValue === "not_triggered" ||
    statusValue === "protected_silent" || statusValue === "timed_out" ||
    statusValue === "failed" || statusValue === "stale"
    ? statusValue
    : null;
  const provenanceVersion = stringValue(metadata, "provenance_version", "provenanceVersion");
  const statusReason = stringValue(metadata, "status_reason", "statusReason");
  const decisionReason = stringValue(metadata, "decision_reason", "decisionReason");
  const runId = stringValue(metadata, "run_id", "runId");
  const decisionId = stringValue(metadata, "decision_id", "decisionId");
  const promptProfile = stringValue(metadata, "prompt_profile", "promptProfile");
  const answerId = stringValue(metadata, "answer_id", "answerId");
  const revision = numberValue(metadata, "revision");
  const triggerType = stringValue(metadata, "trigger_type", "triggerType");
  const userRequest = stringValue(metadata, "user_request", "userRequest");
  return {
    ...(provenanceVersion ? { provenanceVersion } : {}),
    ...(origin ? { origin } : {}),
    ...(localReflexKind ? { localReflexKind } : {}),
    ...(status ? { status } : {}),
    ...(statusReason ? { statusReason } : {}),
    ...(decisionReason ? { decisionReason } : {}),
    ...(runId ? { runId } : {}),
    ...(decisionId ? { decisionId } : {}),
    ...(promptProfile ? { promptProfile } : {}),
    ...(answerId ? { answerId } : {}),
    ...(revision !== null ? { revision } : {}),
    ...(triggerType ? { triggerType } : {}),
    ...(userRequest ? { userRequest } : {}),
  };
}

function interventionLifecycle(metadata: Record<string, unknown>): Partial<FollowUpProjection> {
  const rawEvidenceRevision = metadata.evidence_revision ?? metadata.evidenceRevision;
  const evidenceRevision = typeof rawEvidenceRevision === "number" && Number.isFinite(rawEvidenceRevision)
    ? rawEvidenceRevision
    : typeof rawEvidenceRevision === "string" && rawEvidenceRevision.trim()
      ? rawEvidenceRevision.trim()
      : null;
  const validUntil = numberValue(
    metadata,
    "valid_until_ms",
    "validUntilMs",
    "valid_until",
    "validUntil",
  );
  const lifecycleValue = stringValue(metadata, "lifecycle_action", "lifecycleAction");
  const lifecycleAction = lifecycleValue === "retain" || lifecycleValue === "retract" || lifecycleValue === "deprioritize"
    ? lifecycleValue
    : null;
  const lifecycleStatusValue = stringValue(metadata, "lifecycle_status", "lifecycleStatus");
  const lifecycleStatus = lifecycleStatusValue === "resolved" || lifecycleStatusValue === "retracted" || lifecycleStatusValue === "superseded"
    ? lifecycleStatusValue
    : null;
  const supersedesDecisionIdValue = "supersedes_decision_id" in metadata
    ? metadata.supersedes_decision_id
    : metadata.supersedesDecisionId;
  const supersededByValue = "superseded_by" in metadata ? metadata.superseded_by : metadata.supersededBy;
  return {
    ...(evidenceRevision !== null ? { evidenceRevision } : {}),
    ...(validUntil !== null ? { validUntil } : {}),
    ...(numberValue(metadata, "frozen_at_ms", "frozenAtMs") !== null
      ? { frozenAtMs: numberValue(metadata, "frozen_at_ms", "frozenAtMs")! }
      : {}),
    ...(lifecycleAction ? { lifecycleAction } : {}),
    ...(lifecycleStatus ? { lifecycleStatus } : {}),
    ...(typeof supersedesDecisionIdValue === "string" || supersedesDecisionIdValue === null
      ? { supersedesDecisionId: supersedesDecisionIdValue }
      : {}),
    ...(typeof supersededByValue === "string" || supersededByValue === null ? { supersededBy: supersededByValue } : {}),
  };
}

function eventFollowUp(event: MeetingEvent, lane: "coach" | "semantic" = "coach"): FollowUpProjection | null {
  const hasSemanticLane = "semantic_follow_up" in event.payload || "semanticFollowUp" in event.payload;
  const explicitCoach = asRecord(event.payload.coach_intervention ?? event.payload.coachIntervention);
  const legacyFollowUp = asRecord(event.payload.follow_up ?? event.payload.followUp);
  const value = lane === "semantic"
    ? asRecord(event.payload.semantic_follow_up ?? event.payload.semanticFollowUp)
    : explicitCoach ?? (hasSemanticLane ? null : legacyFollowUp);
  if (!value) return null;
  const coachDecision = lane === "coach"
    ? asRecord(event.payload.coach_decision ?? event.payload.coachDecision)
    : null;
  const metadata = { ...event.payload, ...value, ...(coachDecision ?? {}) };
  const sayThis = stringValue(value, "say_this", "sayThis");
  const whyNow = stringValue(value, "why_now", "whyNow");
  const question = stringValue(value, "question", "recommendation") ?? sayThis;
  const reason = stringValue(value, "reason") ?? whyNow;
  if (!question || !reason) return null;
  const urgency = stringValue(value, "urgency");
  const coachEventType = stringValue(value, "coach_event_type", "coachEventType", "event_type", "eventType");
  const recognizedCoachEventType =
    coachEventType === "question_to_user" || coachEventType === "commitment_risk" ||
    coachEventType === "goal_at_risk" || coachEventType === "contradiction" ||
    coachEventType === "communication_clarity" || coachEventType === "decision_readiness" ||
    coachEventType === "execution_gap" || coachEventType === "discovery_gap" ||
    coachEventType === "experiment_gap"
      ? coachEventType
      : null;
  const title = stringValue(value, "title");
  const confidence = numberValue(value, "confidence");
  const coachingPackage = eventPiCoachingPackage(value.coaching_package ?? value.coachingPackage);
  const uiRenderReceipt = lane === "coach" ? parseCoachUiRenderReceipt(value.ui_render_receipt) : undefined;
  return {
    ...(uiRenderReceipt ? { uiRenderReceipt } : {}),
    ...((value.source_evidence ?? value.sourceEvidence ?? metadata.source_evidence ?? metadata.sourceEvidence) !== undefined ? { sourceEvidence: parseDocumentSources(value.source_evidence ?? value.sourceEvidence ?? metadata.source_evidence ?? metadata.sourceEvidence) } : {}),
    question,
    reason,
    ...(sayThis ? { sayThis } : {}),
    ...(whyNow ? { whyNow } : {}),
    evidenceSegmentIds: stringArray(value.evidence_segment_ids ?? value.evidenceSegmentIds),
    evidenceQuote: stringValue(value, "evidence_quote", "evidenceQuote") ?? "",
    urgency: urgency === "low" || urgency === "high" ? urgency : "medium",
    ...(recognizedCoachEventType ? { coachEventType: recognizedCoachEventType } : {}),
    ...(title ? { title } : {}),
    ...(confidence !== null ? { confidence } : {}),
    ...coachProvenance(metadata),
    ...(coachingPackage ? { coachingPackage } : {}),
    ...parseContributionFields({ ...metadata, ...value }),
    ...interventionLifecycle(metadata),
    formalAi: formalAiFromPayload(event.payload),
  };
}

function decisionLifecycle(value: Record<string, unknown>): Partial<CoachDecisionProjection> {
  const lifecycleValue = stringValue(value, "lifecycle_action", "lifecycleAction");
  const lifecycleAction = lifecycleValue === "retain" || lifecycleValue === "retract" || lifecycleValue === "deprioritize"
    ? lifecycleValue
    : null;
  const lifecycleStatusValue = stringValue(value, "lifecycle_status", "lifecycleStatus");
  const lifecycleStatus = lifecycleStatusValue === "resolved" || lifecycleStatusValue === "retracted" || lifecycleStatusValue === "superseded"
    ? lifecycleStatusValue
    : null;
  const supersedesDecisionIdValue = "supersedes_decision_id" in value
    ? value.supersedes_decision_id
    : value.supersedesDecisionId;
  const supersededByValue = "superseded_by" in value ? value.superseded_by : value.supersededBy;
  return {
    ...(lifecycleAction ? { lifecycleAction } : {}),
    ...(typeof value.lifecycle_refresh === "boolean"
      ? { lifecycleRefresh: value.lifecycle_refresh }
      : typeof value.lifecycleRefresh === "boolean"
        ? { lifecycleRefresh: value.lifecycleRefresh }
        : {}),
    ...(lifecycleStatus ? { lifecycleStatus } : {}),
    ...(typeof supersedesDecisionIdValue === "string" || supersedesDecisionIdValue === null
      ? { supersedesDecisionId: supersedesDecisionIdValue }
      : {}),
    ...(typeof supersededByValue === "string" || supersededByValue === null ? { supersededBy: supersededByValue } : {}),
  };
}

function eventCoachDecision(event: MeetingEvent): CoachDecisionProjection | null {
  const value = asRecord(event.payload.coach_decision ?? event.payload.coachDecision);
  if (!value) return null;
  const originValue = stringValue(value, "origin");
  const statusValue = stringValue(value, "status");
  const origin = originValue === "pi" || originValue === "local_reflex" ||
    originValue === "direct_intelligence" || originValue === "direct_fallback"
    ? originValue
    : undefined;
  const status = statusValue === "intervention" || statusValue === "not_triggered" ||
    statusValue === "protected_silent" || statusValue === "timed_out" ||
    statusValue === "failed" || statusValue === "stale"
    ? statusValue
    : undefined;
  const rawEvidenceRevision = value.evidence_revision ?? value.evidenceRevision;
  const evidenceRevision = typeof rawEvidenceRevision === "number" && Number.isFinite(rawEvidenceRevision)
    ? rawEvidenceRevision
    : typeof rawEvidenceRevision === "string" && rawEvidenceRevision.trim()
      ? rawEvidenceRevision.trim()
      : undefined;
  const validUntil = numberValue(value, "valid_until_ms", "validUntilMs", "valid_until", "validUntil");
  const agentMetrics = parseCoachAgentMetrics(value.agent_metrics ?? value.agentMetrics);
  return {
    ...parseContributionFields(value),
    sourceEvidence: parseDocumentSources(value.source_evidence ?? value.sourceEvidence),
    ...(stringValue(value, "provenance_version", "provenanceVersion") ? { provenanceVersion: stringValue(value, "provenance_version", "provenanceVersion")! } : {}),
    ...(origin ? { origin } : {}),
    ...(status ? { status } : {}),
    ...(stringValue(value, "status_reason", "statusReason") ? { statusReason: stringValue(value, "status_reason", "statusReason")! } : {}),
    ...(stringValue(value, "decision_reason", "decisionReason") ? { decisionReason: stringValue(value, "decision_reason", "decisionReason")! } : {}),
    ...(stringValue(value, "run_id", "runId") ? { runId: stringValue(value, "run_id", "runId")! } : {}),
    ...(stringValue(value, "decision_id", "decisionId") ? { decisionId: stringValue(value, "decision_id", "decisionId")! } : {}),
    ...(evidenceRevision !== undefined ? { evidenceRevision } : {}),
    ...(stringValue(value, "meeting_id", "meetingId") ? { meetingId: stringValue(value, "meeting_id", "meetingId")! } : {}),
    ...(stringValue(value, "job_id", "jobId") ? { jobId: stringValue(value, "job_id", "jobId")! } : {}),
    ...(typeof value.triggered === "boolean" ? { triggered: value.triggered } : {}),
    ...(numberValue(value, "created_at_ms", "createdAtMs") !== null ? { createdAtMs: numberValue(value, "created_at_ms", "createdAtMs")! } : {}),
    ...(numberValue(value, "completed_at_ms", "completedAtMs") !== null ? { completedAtMs: numberValue(value, "completed_at_ms", "completedAtMs")! } : {}),
    ...(numberValue(value, "frozen_at_ms", "frozenAtMs") !== null ? { frozenAtMs: numberValue(value, "frozen_at_ms", "frozenAtMs")! } : {}),
    ...(numberValue(value, "deadline_at_ms", "deadlineAtMs") !== null ? { deadlineAtMs: numberValue(value, "deadline_at_ms", "deadlineAtMs")! } : {}),
    ...(validUntil !== null ? { validUntil } : {}),
    ...(stringValue(value, "prompt_profile", "promptProfile")
      ? { promptProfile: stringValue(value, "prompt_profile", "promptProfile")! }
      : {}),
    ...(stringValue(value, "answer_id", "answerId")
      ? { answerId: stringValue(value, "answer_id", "answerId")! }
      : {}),
    ...(numberValue(value, "revision") !== null
      ? { revision: numberValue(value, "revision")! }
      : {}),
    ...(stringValue(value, "trigger_type", "triggerType")
      ? { triggerType: stringValue(value, "trigger_type", "triggerType")! }
      : {}),
    ...(stringValue(value, "user_request", "userRequest")
      ? { userRequest: stringValue(value, "user_request", "userRequest")! }
      : {}),
    ...decisionLifecycle(value),
    ...(agentMetrics ? { agentMetrics } : {}),
  };
}

export function mergeCoachHistory(current: CoachHistoryEntry[], incoming: CoachHistoryEntry[]): CoachHistoryEntry[] {
  const byKey = new Map<string, CoachHistoryEntry>();
  for (const item of [...current, ...incoming].sort((left, right) => left.createdAtMs - right.createdAtMs)) {
    if (!isCoachInterventionProjection(item)) continue;
    const key = item.decisionId ?? normalizedHistoryText(item.coachEventType, item.question);
    const existing = byKey.get(key);
    if (!existing || item.createdAtMs >= existing.createdAtMs) byKey.set(key, item);
  }
  return [...byKey.values()]
    .sort((left, right) => left.createdAtMs - right.createdAtMs || left.historyId.localeCompare(right.historyId));
}

export function applyCoachSupersession(
  history: CoachHistoryEntry[],
  decision: CoachDecisionProjection | null,
  replacesPrior: boolean,
): CoachHistoryEntry[] {
  const supersedesDecisionId = decision?.supersedesDecisionId;
  const replacementDecisionId = decision?.decisionId;
  if (!replacesPrior || !supersedesDecisionId || !replacementDecisionId || supersedesDecisionId === replacementDecisionId) {
    return history;
  }
  const lifecycleAction = decision.lifecycleAction === "retract" ? "retract" : "deprioritize";
  return history.map((item) => item.decisionId === supersedesDecisionId
    ? {
      ...item,
      lifecycleAction,
      supersededBy: replacementDecisionId,
    }
    : item);
}

export function coachDecisionReplacesPrior(
  decision: CoachDecisionProjection | null,
  hasIntervention: boolean,
): boolean {
  return hasIntervention || decision?.lifecycleAction === "retract" || Boolean(
    decision?.lifecycleRefresh && decision.lifecycleAction === "deprioritize",
  );
}

function coachHistoryEntryFromEvent(event: MeetingEvent, followUp: FollowUpProjection): CoachHistoryEntry {
  const historical = { ...followUp };
  delete historical.uiRenderReceipt;
  return {
    ...historical,
    historyId: event.eventId,
    createdAtMs: event.occurredAtMs,
  };
}

export function applyIntelligence(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  if (next.runtime.phase !== "ended") {
    const followUp = eventFollowUp(event);
    const semanticFollowUp = eventFollowUp(event, "semantic");
    const coachDecision = eventCoachDecision(event);
    const replacesPrior = coachDecisionReplacesPrior(coachDecision, Boolean(followUp));
    const supersededCoachHistory = applyCoachSupersession(
      next.coachHistory,
      coachDecision,
      replacesPrior,
    );
    if (followUp) {
      return {
        ...next,
        followUp,
        semanticFollowUp,
        coachDecision,
        coachHistory: mergeCoachHistory(
          supersededCoachHistory,
          [coachHistoryEntryFromEvent(event, followUp)],
        ),
      };
    } else if (replacesPrior || !next.followUp) {
      return {
        ...next,
        followUp: null,
        semanticFollowUp,
        coachDecision,
        coachHistory: supersededCoachHistory,
      };
    } else {
      return {
        ...next,
        semanticFollowUp,
        coachHistory: supersededCoachHistory,
      };
    }
  }
  return next;
}
