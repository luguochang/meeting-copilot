import { parseCopilotSnapshot } from "../../domain/copilotV2";
import {
  isLocalReflexCoachProjection,
  type ActionItemProjection,
  type CoachDueWorkItem,
  type CoachHistoryEntry,
  type DataGovernanceSettings,
  type DataRetentionPolicy,
  type DecisionCandidate,
  type EventsPage,
  type MeetingEvent,
  type MeetingHistory,
  type MeetingHistoryItem,
  type MeetingHistoryPage,
  type MeetingSnapshot,
  type OpenQuestionProjection,
  type RecentContextEntry,
  type RiskProjection,
} from "../../domain/events";
import { parseAudioStatus, parseAudioSummary } from "./audio";
import {
  parseCoachDecision,
  parseCoachDueWorkItem,
  parseCoachHistoryEntry,
  parseFollowUp,
  parseRecentContextEntry,
} from "./coaching";
import {
  ContractError,
  first,
  optionalBoolean,
  optionalNumber,
  optionalRecord,
  optionalString,
  record,
  requiredNumber,
  requiredString,
  type JsonRecord,
} from "./common";
import { factValues, parseActionItem, parseApproach, parseDecisionCandidate, parseRisk } from "./facts";
import { parseImportJob, parseMinutes, parseReviewDocuments, parseReviewJobs, parseTitleSource } from "./review";
import { parseCaptureSummary, parseRuntime } from "./runtime";
import { parseQuestion, parseSuggestion, parseTopic } from "./suggestions";
import {
  parseLiveAnalysisProfile,
  parseOptionalSemanticParagraph,
  parsePartial,
  parseSegment,
  parseSemanticParagraph,
  parseSpeakerRevisionPayload,
} from "./transcript";

function factProjections(decisionValues: unknown[], actionValues: unknown[], riskValues: unknown[]) {
  return {
    decisionCandidates: decisionValues
      .map(parseDecisionCandidate)
      .filter((item): item is DecisionCandidate => item !== null),
    actionItems: actionValues
      .map(parseActionItem)
      .filter((item): item is ActionItemProjection => item !== null),
    risks: riskValues
      .map(parseRisk)
      .filter((item): item is RiskProjection => item !== null),
  };
}

function snapshotCoach(source: JsonRecord) {
  const coachHistoryValues = first(source, "coach_history", "coachHistory");
  const coachDueValues = first(source, "coach_due_items", "coachDueItems");
  const recentContextHistoryValues = first(source, "recent_context_history", "recentContextHistory");
  const coachDecisionValue = first(source, "coach_decision", "coachDecision");
  const coachInterventionValue = first(source, "coach_intervention", "coachIntervention");
  const semanticFollowUpValue = first(source, "semantic_follow_up", "semanticFollowUp");
  const hasProvenanceLanes = coachInterventionValue !== undefined ||
    semanticFollowUpValue !== undefined || coachDecisionValue !== undefined;
  const explicitCoachFollowUp = parseFollowUp(coachInterventionValue, coachDecisionValue);
  const legacyFollowUp = coachInterventionValue === undefined || coachInterventionValue === null
    ? parseFollowUp(first(source, "follow_up", "followUp"), coachDecisionValue)
    : null;
  const trustedLegacyCoachFollowUp = legacyFollowUp && isLocalReflexCoachProjection(legacyFollowUp)
    ? legacyFollowUp
    : null;
  const parsedFollowUp = explicitCoachFollowUp ?? (
    hasProvenanceLanes ? trustedLegacyCoachFollowUp : legacyFollowUp
  );
  const parsedCoachDecision = parseCoachDecision(coachDecisionValue);
  const trustedCoachDecision = parsedCoachDecision?.origin === "local_reflex" &&
    parsedCoachDecision.status === "intervention" && !parsedFollowUp
    ? null
    : parsedCoachDecision;
  return { parsedFollowUp, semanticFollowUpValue, trustedCoachDecision, coachHistoryValues, coachDueValues, recentContextHistoryValues };
}

function coachProjections(data: ReturnType<typeof snapshotCoach>) {
  const { parsedFollowUp, semanticFollowUpValue, trustedCoachDecision, coachHistoryValues, coachDueValues, recentContextHistoryValues } = data;
  return {
    followUp: parsedFollowUp,
    semanticFollowUp: parseFollowUp(semanticFollowUpValue),
    coachDecision: trustedCoachDecision,
    coachHistory: Array.isArray(coachHistoryValues)
      ? coachHistoryValues.map(parseCoachHistoryEntry).filter((item): item is CoachHistoryEntry => item !== null)
      : [],
    coachDueItems: Array.isArray(coachDueValues)
      ? coachDueValues.map(parseCoachDueWorkItem).filter((item): item is CoachDueWorkItem => item !== null)
      : [],
    recentContextHistory: Array.isArray(recentContextHistoryValues)
      ? recentContextHistoryValues.map(parseRecentContextEntry).filter((item): item is RecentContextEntry => item !== null)
      : [],
  };
}

function extraDiagnostics(source: JsonRecord) {
  const knownKeys = new Set([
    "copilot_v2",
    "live_analysis_profile", "liveAnalysisProfile", "live_analysis_profile_locked", "liveAnalysisProfileLocked",
    "meeting_id", "meetingId", "title", "last_seq", "lastSeq", "segments", "suggestions",
    "semantic_paragraphs", "semanticParagraphs", "active_paragraph", "activeParagraph",
    "decision_candidates", "decisionCandidates", "action_items", "actionItems", "risks", "riskItems",
    "current_topic", "currentTopic", "open_questions", "openQuestions", "open_question", "openQuestion",
    "follow_up", "followUp", "coach_intervention", "coachIntervention", "semantic_follow_up", "semanticFollowUp",
    "coach_decision", "coachDecision", "coach_history", "coachHistory", "recent_context_history", "recentContextHistory",
    "active_partial", "activePartial", "minutes", "approach_cards", "approachCards", "approach_artifact", "approachArtifact", "review_jobs", "reviewJobs",
    "audio", "runtime", "meeting_status", "meetingStatus", "status", "diagnostics", "transcript_page", "jobs",
    "title_source", "titleSource", "updated_at_ms", "updatedAtMs", "documents", "review_documents", "reviewDocuments",
    "import_job", "importJob",
  ]);
  return Object.fromEntries(Object.entries(source).filter(([key]) => !knownKeys.has(key)));
}

export function parseMeetingSnapshot(value: unknown): MeetingSnapshot {
  const source = record(value);
  const liveAnalysisProfileLocked = first(source, "live_analysis_profile_locked", "liveAnalysisProfileLocked");
  if (liveAnalysisProfileLocked !== undefined && typeof liveAnalysisProfileLocked !== "boolean") throw new ContractError("本场帮助方式锁定状态无效，请刷新会议状态。");
  const meetingId = requiredString(first(source, "meeting_id", "meetingId"), "meeting_id");
  const segmentValues = source.segments;
  const semanticParagraphValues = first(source, "semantic_paragraphs", "semanticParagraphs");
  const suggestionValues = source.suggestions;
  if (!Array.isArray(segmentValues)) throw new ContractError("segments must be an array");
  if (!Array.isArray(suggestionValues)) throw new ContractError("suggestions must be an array");

  const questionsValue = first(source, "open_questions", "openQuestions", "open_question", "openQuestion");
  const questionValues = Array.isArray(questionsValue) ? questionsValue : questionsValue === undefined || questionsValue === null ? [] : [questionsValue];
  const reviewJobs = parseReviewJobs(first(source, "review_jobs", "reviewJobs"), meetingId);
  const decisionValues = factValues(source, "decision_candidates", "decisionCandidates");
  const actionValues = factValues(source, "action_items", "actionItems");
  const riskValues = factValues(source, "risks", "riskItems");
  const coach = snapshotCoach(source);
  const unknownDiagnostics = extraDiagnostics(source);
  return {
    meetingId,
    copilotV2: parseCopilotSnapshot(source.copilot_v2),
    liveAnalysisProfile: parseLiveAnalysisProfile(first(source, "live_analysis_profile", "liveAnalysisProfile")),
    liveAnalysisProfileLocked,
    title: optionalString(source.title),
    titleSource: parseTitleSource(first(source, "title_source", "titleSource")),
    updatedAtMs: optionalNumber(first(source, "updated_at_ms", "updatedAtMs")) ?? 0,
    lastSeq: requiredNumber(first(source, "last_seq", "lastSeq"), "last_seq"),
    segments: segmentValues.map(parseSegment),
    semanticParagraphs: Array.isArray(semanticParagraphValues)
      ? semanticParagraphValues.map(parseSemanticParagraph)
      : [],
    activeParagraph: parseOptionalSemanticParagraph(
      first(source, "active_paragraph", "activeParagraph"),
    ),
    activePartial: parsePartial(first(source, "active_partial", "activePartial")),
    suggestions: suggestionValues.map(parseSuggestion),
    ...factProjections(decisionValues, actionValues, riskValues),
    currentTopic: parseTopic(first(source, "current_topic", "currentTopic")),
    openQuestions: questionValues.map(parseQuestion).filter((item): item is OpenQuestionProjection => item !== null),
    ...coachProjections(coach),
    minutes: parseMinutes(source.minutes),
    approach: parseApproach(first(source, "approach_cards", "approachCards"), reviewJobs.approach,
      first(source, "approach_artifact", "approachArtifact")),
    reviewJobs,
    documents: parseReviewDocuments(first(source, "documents", "review_documents", "reviewDocuments"), meetingId),
    importJob: parseImportJob(first(source, "import_job", "importJob")),
    audio: parseAudioSummary(source.audio),
    runtime: parseRuntime(source),
    diagnostics: {
      ...unknownDiagnostics,
      ...(optionalRecord(source.diagnostics) ?? {}),
    },
  };
}

export function parseMeetingEvent(value: unknown, index = 0): MeetingEvent {
  const item = record(value, `events[${index}]`);
  const meetingId = requiredString(
    first(item, "meeting_id", "meetingId"),
    `events[${index}].meeting_id`,
  );
  const type = requiredString(item.type, `events[${index}].type`);
  const aggregateType = requiredString(
    first(item, "aggregate_type", "aggregateType"),
    `events[${index}].aggregate_type`,
  );
  const aggregateId = requiredString(
    first(item, "aggregate_id", "aggregateId"),
    `events[${index}].aggregate_id`,
  );
  const payload = type === "transcript.segment.speaker_revised"
    ? parseSpeakerRevisionPayload(
      item.payload,
      `events[${index}].payload`,
      meetingId,
      aggregateType,
      aggregateId,
    )
    : optionalRecord(item.payload) ?? {};
  return {
    meetingId,
    seq: requiredNumber(item.seq, `events[${index}].seq`),
    eventId: requiredString(first(item, "event_id", "eventId"), `events[${index}].event_id`),
    type,
    aggregateType,
    aggregateId,
    occurredAtMs: requiredNumber(first(item, "occurred_at_ms", "occurredAtMs"), `events[${index}].occurred_at_ms`),
    correlationId: optionalString(first(item, "correlation_id", "correlationId")),
    causationId: optionalString(first(item, "causation_id", "causationId")),
    idempotencyKey: requiredString(first(item, "idempotency_key", "idempotencyKey"), `events[${index}].idempotency_key`),
    payload,
    publishedAtMs: optionalNumber(first(item, "published_at_ms", "publishedAtMs")),
  };
}

export function parseEventsPage(value: unknown): EventsPage {
  const source = record(value);
  if (!Array.isArray(source.events)) throw new ContractError("events must be an array");
  const lastSeq = requiredNumber(first(source, "last_seq", "lastSeq"), "last_seq");
  return {
    meetingId: requiredString(first(source, "meeting_id", "meetingId"), "meeting_id"),
    afterSeq: requiredNumber(first(source, "after_seq", "afterSeq"), "after_seq"),
    lastSeq,
    events: source.events.map(parseMeetingEvent),
    hasMore: optionalBoolean(first(source, "has_more", "hasMore")) ?? false,
    nextAfterSeq: optionalNumber(first(source, "next_after_seq", "nextAfterSeq")) ?? lastSeq,
  };
}

function parseMeetingPhase(value: unknown): MeetingHistoryItem["phase"] {
  return value === "live" || value === "ended" ? value : "unknown";
}

function parseHistoryItem(value: unknown, index: number): MeetingHistoryItem {
  const item = record(value, `meetings[${index}]`);
  return {
    meetingId: requiredString(first(item, "id", "meeting_id", "meetingId"), `meetings[${index}].id`),
    projectId: optionalString(first(item, "project_id", "projectId")),
    projectName: optionalString(first(item, "project_name", "projectName")),
    title: optionalString(item.title),
    titleSource: parseTitleSource(first(item, "title_source", "titleSource")),
    phase: parseMeetingPhase(first(item, "state", "phase")),
    startedAtMs: optionalNumber(first(item, "started_at_ms", "startedAtMs")),
    endedAtMs: optionalNumber(first(item, "ended_at_ms", "endedAtMs")),
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
    segmentCount: optionalNumber(first(item, "segment_count", "segmentCount")) ?? 0,
    suggestionCount: optionalNumber(first(item, "suggestion_count", "suggestionCount")) ?? 0,
    audioDurationMs: optionalNumber(first(item, "audio_duration_ms", "audioDurationMs")) ?? 0,
    hasMinutes: optionalBoolean(first(item, "has_minutes", "hasMinutes")) ?? false,
    capture: parseCaptureSummary(first(item, "capture", "capture_state", "captureState")),
    reviewJobs: parseReviewJobs(first(item, "review_jobs", "reviewJobs"), requiredString(first(item, "id", "meeting_id", "meetingId"), `meetings[${index}].id`)),
    importJob: parseImportJob(first(item, "import_job", "importJob")),
    audioStatus: parseAudioStatus(first(item, "audio_status", "audioStatus")),
  };
}

export function parseMeetingHistory(value: unknown): MeetingHistory {
  const source = record(value);
  if (!Array.isArray(source.meetings)) throw new ContractError("meetings must be an array");
  return { meetings: source.meetings.map(parseHistoryItem) };
}

export function parseMeetingHistoryPage(value: unknown): MeetingHistoryPage {
  const source = record(value);
  const history = parseMeetingHistory(source);
  const rawCursor = first(source, "next_cursor", "nextCursor");
  let nextCursor: MeetingHistoryPage["nextCursor"] = null;
  if (rawCursor !== null && rawCursor !== undefined) {
    const cursor = record(rawCursor, "next_cursor");
    nextCursor = {
      beforeUpdatedAtMs: requiredNumber(
        first(cursor, "before_updated_at_ms", "beforeUpdatedAtMs"),
        "next_cursor.before_updated_at_ms",
      ),
      beforeMeetingId: requiredString(
        first(cursor, "before_meeting_id", "beforeMeetingId"),
        "next_cursor.before_meeting_id",
      ),
    };
  }
  const hasMore = optionalBoolean(first(source, "has_more", "hasMore")) ?? false;
  if (hasMore && !nextCursor) throw new ContractError("next_cursor is required when has_more is true");
  return { ...history, hasMore, nextCursor };
}

export function parseDataGovernanceSettings(value: unknown): DataGovernanceSettings {
  const source = record(value);
  const rawPolicy = first(source, "retention_policy", "retentionPolicy");
  const policy = rawPolicy === "manual_only" ? "local_until_user_deletes" : rawPolicy;
  if (!(policy === "local_until_user_deletes" || policy === "30_days" ||
    policy === "90_days" || policy === "365_days")) {
    throw new ContractError("retention_policy is unsupported");
  }
  return {
    retentionPolicy: policy as DataRetentionPolicy,
    updatedAtMs: requiredNumber(first(source, "updated_at_ms", "updatedAtMs"), "updated_at_ms"),
  };
}
