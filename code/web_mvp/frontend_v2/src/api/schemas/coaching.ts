import { parseCoachAgentMetrics } from "../../domain/coachAgentMetrics";
import { parseCoachUiRenderReceipt } from "../../domain/coachUiRenderReceipt";
import { parseContributionFields } from "../../domain/contribution";
import {
  isLocalReflexCoachProjection,
  type CoachDecisionOrigin,
  type CoachDecisionProjection,
  type CoachDecisionStatus,
  type CoachDueWorkItem,
  type CoachHistoryEntry,
  type FollowUpProjection,
  type LocalReflexKind,
  type PiCoachingPackage,
  type RecentContextEntry,
} from "../../domain/events";
import { parseDocumentSources } from "../sourceEvidence";
import {
  ContractError,
  first,
  optionalNumber,
  optionalRecord,
  optionalString,
  record,
  strings,
  type JsonRecord,
} from "./common";
import { parseFormalAi } from "./facts";

function likelyQuestions(item: JsonRecord) {
  const followUpsRaw = first(item, "likely_follow_ups", "likelyFollowUps");
  if (!Array.isArray(followUpsRaw) || followUpsRaw.length > 2) {
    throw new ContractError("Pi coaching package.likely_follow_ups must be a bounded array");
  }
  return followUpsRaw.map((entry, index) => {
    const followUp = record(entry, `Pi coaching package.likely_follow_ups[${index}]`);
    const question = optionalString(followUp.question);
    const answerAngle = optionalString(first(followUp, "answer_angle", "answerAngle"));
    if (!question || !answerAngle) {
      throw new ContractError(`Pi coaching package.likely_follow_ups[${index}] is incomplete`);
    }
    return { question, answerAngle };
  });
}

function parsePiCoachingPackage(value: unknown): PiCoachingPackage | null {
  if (value === undefined || value === null) return null;
  const item = record(value, "Pi coaching package");
  const requiredText = (key: string, alias?: string): string => {
    const parsed = optionalString(first(item, key, ...(alias ? [alias] : [])));
    if (!parsed) throw new ContractError(`Pi coaching package.${key} must be non-empty text`);
    return parsed;
  };
  const textList = (key: string, alias?: string, maximum = 3): string[] => {
    const raw = first(item, key, ...(alias ? [alias] : []));
    if (!Array.isArray(raw) || raw.length > maximum) {
      throw new ContractError(`Pi coaching package.${key} must be a bounded array`);
    }
    return raw.map((entry, index) => {
      const parsed = optionalString(entry);
      if (!parsed) throw new ContractError(`Pi coaching package.${key}[${index}] must be non-empty text`);
      return parsed;
    });
  };
  const likelyFollowUps = likelyQuestions(item);
  const evidenceRefsRaw = first(item, "evidence_refs", "evidenceRefs");
  if (!Array.isArray(evidenceRefsRaw) || evidenceRefsRaw.length === 0 || evidenceRefsRaw.length > 12) {
    throw new ContractError("Pi coaching package.evidence_refs must be a non-empty bounded array");
  }
  const evidenceRefs = evidenceRefsRaw.map((entry, index) => {
    const ref = record(entry, `Pi coaching package.evidence_refs[${index}]`);
    const segmentId = optionalString(first(ref, "segment_id", "segmentId"));
    const quote = optionalString(ref.quote);
    if (!segmentId || !quote) {
      throw new ContractError(`Pi coaching package.evidence_refs[${index}] is incomplete`);
    }
    return { segmentId, quote };
  });
  const confidence = optionalNumber(item.confidence);
  if (confidence === null || confidence < 0 || confidence > 1) {
    throw new ContractError("Pi coaching package.confidence must be between 0 and 1");
  }
  return {
    headline: requiredText("headline"),
    questionIntent: requiredText("question_intent", "questionIntent"),
    coreJudgement: requiredText("core_judgement", "coreJudgement"),
    whyItMatters: requiredText("why_it_matters", "whyItMatters"),
    sayThisAddition: requiredText("say_this_addition", "sayThisAddition"),
    missingPoints: textList("missing_points", "missingPoints"),
    constraints: textList("constraints"),
    risks: textList("risks"),
    nextActions: textList("next_actions", "nextActions"),
    likelyFollowUps,
    evidenceRefs,
    confidence,
  };
}

function coachContext(item: JsonRecord): Partial<FollowUpProjection> {
  const coachEventTypeValue = optionalString(first(item, "coach_event_type", "coachEventType", "event_type", "eventType"));
  const coachEventType =
    coachEventTypeValue === "question_to_user" || coachEventTypeValue === "commitment_risk" ||
    coachEventTypeValue === "goal_at_risk" || coachEventTypeValue === "contradiction" ||
    coachEventTypeValue === "communication_clarity" || coachEventTypeValue === "decision_readiness" ||
    coachEventTypeValue === "execution_gap" || coachEventTypeValue === "discovery_gap" ||
    coachEventTypeValue === "experiment_gap"
      ? coachEventTypeValue
      : null;
  const title = optionalString(first(item, "title"));
  const confidence = optionalNumber(first(item, "confidence"));
  const originValue = optionalString(first(item, "origin"));
  const origin = (
    originValue === "pi" || originValue === "local_reflex" ||
    originValue === "direct_intelligence" || originValue === "direct_fallback"
  ) ? originValue as CoachDecisionOrigin : null;
  const localReflexKindValue = optionalString(first(item, "local_reflex_kind", "localReflexKind"));
  const localReflexKind = (
    localReflexKindValue === "missing_next_step" || localReflexKindValue === "communication_clarity" ||
    localReflexKindValue === "strong_objection" || localReflexKindValue === "pending_question"
  ) ? localReflexKindValue as LocalReflexKind : null;
  const statusValue = optionalString(first(item, "status"));
  const status = (
    statusValue === "intervention" || statusValue === "not_triggered" ||
    statusValue === "protected_silent" || statusValue === "timed_out" ||
    statusValue === "failed" || statusValue === "stale"
  ) ? statusValue as CoachDecisionStatus : null;
  const provenanceVersion = optionalString(first(item, "provenance_version", "provenanceVersion"));
  const statusReason = optionalString(first(item, "status_reason", "statusReason"));
  const decisionReason = optionalString(first(item, "decision_reason", "decisionReason"));
  const runId = optionalString(first(item, "run_id", "runId"));
  const decisionId = optionalString(first(item, "decision_id", "decisionId"));
  const promptProfile = optionalString(first(item, "prompt_profile", "promptProfile"));
  const answerId = optionalString(first(item, "answer_id", "answerId"));
  const revision = optionalNumber(first(item, "revision"));
  const triggerType = optionalString(first(item, "trigger_type", "triggerType"));
  const userRequest = optionalString(first(item, "user_request", "userRequest"));
  const coachingPackage = parsePiCoachingPackage(first(item, "coaching_package", "coachingPackage"));
  return {
    ...(coachEventType ? { coachEventType } : {}),
    ...(title ? { title } : {}),
    ...(confidence !== null ? { confidence } : {}),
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
    ...(coachingPackage ? { coachingPackage } : {}),
  };
}

function followUpTiming(item: JsonRecord): Partial<FollowUpProjection> {
  const evidenceRevisionValue = first(item, "evidence_revision", "evidenceRevision");
  const evidenceRevision = typeof evidenceRevisionValue === "number" && Number.isFinite(evidenceRevisionValue)
    ? evidenceRevisionValue
    : optionalString(evidenceRevisionValue);
  const validUntil = optionalNumber(first(
    item,
    "valid_until_ms",
    "validUntilMs",
    "valid_until",
    "validUntil",
  ));
  const softDeadlineAtMs = optionalNumber(first(item, "soft_deadline_at_ms", "softDeadlineAtMs"));
  const softCutoffElapsedMs = optionalNumber(first(item, "soft_cutoff_elapsed_ms", "softCutoffElapsedMs"));
  const softTimeoutProjectionAtMs = optionalNumber(
    first(item, "soft_timeout_projection_at_ms", "softTimeoutProjectionAtMs"),
  );
  const deliveryStatusValue = optionalString(first(item, "delivery_status", "deliveryStatus"));
  const deliveryStatus = deliveryStatusValue === "on_time" || deliveryStatusValue === "too_late" || deliveryStatusValue === "not_applicable"
    ? deliveryStatusValue
    : null;
  const softCutoffTriggered = typeof item.soft_cutoff_triggered === "boolean"
    ? item.soft_cutoff_triggered
    : typeof item.softCutoffTriggered === "boolean" ? item.softCutoffTriggered : null;
  const lateResultDiscarded = typeof item.late_result_discarded === "boolean"
    ? item.late_result_discarded
    : typeof item.lateResultDiscarded === "boolean" ? item.lateResultDiscarded : null;
  const lifecycleValue = optionalString(first(item, "lifecycle_action", "lifecycleAction"));
  const lifecycleAction = lifecycleValue === "retain" || lifecycleValue === "retract" || lifecycleValue === "deprioritize"
    ? lifecycleValue
    : null;
  const lifecycleStatusValue = optionalString(first(item, "lifecycle_status", "lifecycleStatus"));
  const lifecycleStatus = lifecycleStatusValue === "resolved" || lifecycleStatusValue === "retracted" || lifecycleStatusValue === "superseded"
    ? lifecycleStatusValue
    : null;
  const supersedesDecisionIdValue = first(item, "supersedes_decision_id", "supersedesDecisionId");
  const supersededByValue = first(item, "superseded_by", "supersededBy");
  return {
    ...(evidenceRevision !== null ? { evidenceRevision } : {}),
    ...(validUntil !== null ? { validUntil } : {}),
    ...(optionalNumber(first(item, "frozen_at_ms", "frozenAtMs")) !== null
      ? { frozenAtMs: optionalNumber(first(item, "frozen_at_ms", "frozenAtMs"))! }
      : {}),
    ...(softDeadlineAtMs !== null ? { softDeadlineAtMs } : {}),
    ...(softCutoffElapsedMs !== null ? { softCutoffElapsedMs } : {}),
    ...(softTimeoutProjectionAtMs !== null ? { softTimeoutProjectionAtMs } : {}),
    ...(deliveryStatus ? { deliveryStatus } : {}),
    ...(softCutoffTriggered !== null ? { softCutoffTriggered } : {}),
    ...(lateResultDiscarded !== null ? { lateResultDiscarded } : {}),
    ...(lifecycleAction ? { lifecycleAction } : {}),
    ...(lifecycleStatus ? { lifecycleStatus } : {}),
    ...(typeof supersedesDecisionIdValue === "string" || supersedesDecisionIdValue === null
      ? { supersedesDecisionId: supersedesDecisionIdValue }
      : {}),
    ...(typeof supersededByValue === "string" || supersededByValue === null ? { supersededBy: supersededByValue } : {}),
  };
}

export function parseFollowUp(value: unknown, metadataValue?: unknown): FollowUpProjection | null {
  const rawItem = optionalRecord(value);
  if (!rawItem) return null;
  const item = { ...(optionalRecord(metadataValue) ?? {}), ...rawItem };
  const sayThis = optionalString(first(item, "say_this", "sayThis"));
  const whyNow = optionalString(first(item, "why_now", "whyNow"));
  const question = optionalString(first(item, "question", "recommendation")) ?? sayThis;
  const reason = optionalString(first(item, "reason")) ?? whyNow;
  if (!question || !reason) return null;
  const urgencyValue = optionalString(first(item, "urgency"));
  const urgency = urgencyValue === "low" || urgencyValue === "medium" || urgencyValue === "high"
    ? urgencyValue
    : "medium";
  const context = coachContext(item);
  const timing = followUpTiming(item);
  const uiRenderReceipt = parseCoachUiRenderReceipt(item.ui_render_receipt);
  const parsed: FollowUpProjection = {
    ...(uiRenderReceipt ? { uiRenderReceipt } : {}),
    sourceEvidence: parseDocumentSources(first(item, "source_evidence", "sourceEvidence") ?? (metadataValue && typeof metadataValue === "object" ? first(metadataValue as Record<string, unknown>, "source_evidence", "sourceEvidence") : undefined)),
    question,
    reason,
    ...(sayThis ? { sayThis } : {}),
    ...(whyNow ? { whyNow } : {}),
    evidenceSegmentIds: strings(first(item, "evidence_segment_ids", "evidenceSegmentIds")),
    evidenceQuote: optionalString(first(item, "evidence_quote", "evidenceQuote")) ?? "",
    urgency,
    ...context,
    ...parseContributionFields(item),
    ...timing,
    formalAi: parseFormalAi(item),
  };
  return parsed.origin === "local_reflex" && !isLocalReflexCoachProjection(parsed) ? null : parsed;
}

function decisionLifecycle(item: JsonRecord): Partial<CoachDecisionProjection> {
  const stringField = (snake: string, camel: string) => optionalString(first(item, snake, camel)) ?? undefined;
  const lifecycleValue = stringField("lifecycle_action", "lifecycleAction");
  const lifecycleAction = lifecycleValue === "retain" || lifecycleValue === "retract" || lifecycleValue === "deprioritize"
    ? lifecycleValue
    : undefined;
  const lifecycleStatusValue = stringField("lifecycle_status", "lifecycleStatus");
  const lifecycleStatus = lifecycleStatusValue === "resolved" || lifecycleStatusValue === "retracted" || lifecycleStatusValue === "superseded"
    ? lifecycleStatusValue
    : undefined;
  const supersedesDecisionIdValue = first(item, "supersedes_decision_id", "supersedesDecisionId");
  const supersededByValue = first(item, "superseded_by", "supersededBy");
  return {
    lifecycleAction,
    lifecycleRefresh: typeof item.lifecycle_refresh === "boolean"
      ? item.lifecycle_refresh
      : typeof item.lifecycleRefresh === "boolean"
        ? item.lifecycleRefresh
        : undefined,
    lifecycleStatus,
    ...(typeof supersedesDecisionIdValue === "string" || supersedesDecisionIdValue === null
      ? { supersedesDecisionId: supersedesDecisionIdValue }
      : {}),
    ...(typeof supersededByValue === "string" || supersededByValue === null ? { supersededBy: supersededByValue } : {}),
  };
}

function decisionTiming(item: JsonRecord): Partial<CoachDecisionProjection> {
  const stringField = (snake: string, camel: string) => optionalString(first(item, snake, camel)) ?? undefined;
  const numberField = (snake: string, camel: string) => optionalNumber(first(item, snake, camel)) ?? undefined;
  return {
    createdAtMs: numberField("created_at_ms", "createdAtMs"),
    completedAtMs: numberField("completed_at_ms", "completedAtMs"),
    frozenAtMs: numberField("frozen_at_ms", "frozenAtMs"),
    deadlineAtMs: numberField("deadline_at_ms", "deadlineAtMs"),
    softDeadlineAtMs: numberField("soft_deadline_at_ms", "softDeadlineAtMs"),
    softCutoffElapsedMs: numberField("soft_cutoff_elapsed_ms", "softCutoffElapsedMs"),
    softTimeoutProjectionAtMs: numberField(
      "soft_timeout_projection_at_ms",
      "softTimeoutProjectionAtMs",
    ),
    deliveryStatus: (() => {
      const value = stringField("delivery_status", "deliveryStatus");
      return value === "on_time" || value === "too_late" || value === "not_applicable"
        ? value
        : undefined;
    })(),
    softCutoffTriggered: typeof item.soft_cutoff_triggered === "boolean"
      ? item.soft_cutoff_triggered
      : typeof item.softCutoffTriggered === "boolean"
        ? item.softCutoffTriggered
        : undefined,
    lateResultDiscarded: typeof item.late_result_discarded === "boolean"
      ? item.late_result_discarded
      : typeof item.lateResultDiscarded === "boolean"
        ? item.lateResultDiscarded
        : undefined,
    validUntil: numberField("valid_until_ms", "validUntilMs"),
  };
}

export function parseCoachDecision(value: unknown): CoachDecisionProjection | null {
  const item = optionalRecord(value);
  if (!item) return null;
  const originValue = optionalString(first(item, "origin"));
  const statusValue = optionalString(first(item, "status"));
  const origin = originValue === "pi" || originValue === "local_reflex" ||
    originValue === "direct_intelligence" || originValue === "direct_fallback"
    ? originValue as CoachDecisionProjection["origin"]
    : undefined;
  const status = statusValue === "intervention" || statusValue === "not_triggered" ||
    statusValue === "protected_silent" || statusValue === "timed_out" ||
    statusValue === "failed" || statusValue === "stale"
    ? statusValue as CoachDecisionProjection["status"]
    : undefined;
  const rawEvidenceRevision = first(item, "evidence_revision", "evidenceRevision");
  const evidenceRevision = typeof rawEvidenceRevision === "number" && Number.isFinite(rawEvidenceRevision)
    ? rawEvidenceRevision
    : optionalString(rawEvidenceRevision) ?? undefined;
  const stringField = (snake: string, camel: string) => optionalString(first(item, snake, camel)) ?? undefined;
  const numberField = (snake: string, camel: string) => optionalNumber(first(item, snake, camel)) ?? undefined;
  const lifecycle = decisionLifecycle(item);
  const agentMetrics = parseCoachAgentMetrics(first(item, "agent_metrics", "agentMetrics"));
  return {
    ...parseContributionFields(item),
    sourceEvidence: parseDocumentSources(first(item, "source_evidence", "sourceEvidence")),
    provenanceVersion: stringField("provenance_version", "provenanceVersion"),
    origin,
    status,
    statusReason: stringField("status_reason", "statusReason"),
    decisionReason: stringField("decision_reason", "decisionReason"),
    runId: stringField("run_id", "runId"),
    decisionId: stringField("decision_id", "decisionId"),
    evidenceRevision,
    meetingId: stringField("meeting_id", "meetingId"),
    jobId: stringField("job_id", "jobId"),
    triggered: typeof item.triggered === "boolean" ? item.triggered : undefined,
    ...decisionTiming(item),
    promptProfile: stringField("prompt_profile", "promptProfile"),
    answerId: stringField("answer_id", "answerId"),
    revision: numberField("revision", "revision"),
    triggerType: stringField("trigger_type", "triggerType"),
    userRequest: stringField("user_request", "userRequest"),
    ...lifecycle,
    ...(agentMetrics ? { agentMetrics } : {}),
  };
}

export function parseCoachHistoryEntry(value: unknown, index: number): CoachHistoryEntry | null {
  const item = optionalRecord(value);
  const followUp = parseFollowUp(value, item ? first(item, "coach_decision", "coachDecision") : undefined);
  if (!item || !followUp) return null;
  delete followUp.uiRenderReceipt;
  return {
    ...followUp,
    historyId: optionalString(first(item, "history_id", "historyId")) ?? `coach-history-${index}`,
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
  };
}

export function parseCoachDueWorkItem(value: unknown): CoachDueWorkItem | null {
  const item = optionalRecord(value);
  if (!item) return null;
  const itemId = optionalString(first(item, "item_id", "itemId"));
  const nextCheckAtMs = optionalNumber(first(item, "next_check_at_ms", "nextCheckAtMs"));
  if (!itemId || item.status !== "due" || nextCheckAtMs === null) return null;
  return {
    itemId,
    status: "due",
    nextCheckAtMs,
    coachEventType: optionalString(first(item, "coach_event_type", "coachEventType")) as CoachDueWorkItem["coachEventType"],
    title: optionalString(item.title),
    evidenceSegmentIds: strings(first(item, "evidence_segment_ids", "evidenceSegmentIds")),
    evidenceQuote: optionalString(first(item, "evidence_quote", "evidenceQuote")) ?? "",
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
  };
}

export function parseRecentContextEntry(value: unknown, index: number): RecentContextEntry | null {
  const item = optionalRecord(value);
  if (!item) return null;
  const title = optionalString(item.title);
  const kind = optionalString(item.kind);
  if (!title || (kind !== "topic" && kind !== "decision" && kind !== "question")) return null;
  return {
    contextId: optionalString(first(item, "context_id", "contextId")) ?? `recent-context-${index}`,
    kind,
    title,
    summary: optionalString(item.summary),
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
    evidenceSegmentIds: strings(first(item, "evidence_segment_ids", "evidenceSegmentIds")),
    formalAi: parseFormalAi(item),
  };
}
