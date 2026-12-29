import { type MeetingCaptureSummary, type MeetingRuntime, type RuntimeIndicator, type RuntimeState } from "../../domain/events";
import { first, optionalNumber, optionalRecord, optionalString, type JsonRecord } from "./common";

function runtimeState(value: unknown): RuntimeState {
  return value === "active" || value === "busy" || value === "idle" || value === "paused" || value === "offline" || value === "error"
    ? value
    : "unknown";
}

function parseUnderstandingStatus(value: unknown): RuntimeIndicator["understandingStatus"] {
  switch (value) {
    case "waiting_reanalysis": case "reanalysis_queued": case "reanalysis_running":
    case "revision_deferred": case "reanalysis_deferred": case "partial_review":
      return value;
    default:
      return undefined;
  }
}

function parseIndicator(value: unknown, fallbackLabel: string): RuntimeIndicator {
  if (typeof value === "string") {
    return { state: runtimeState(value), label: fallbackLabel, level: null, detail: null };
  }
  const item = optionalRecord(value);
  if (!item) return { state: "unknown", label: fallbackLabel, level: null, detail: null };
  const rawCapabilities = optionalRecord(item.capabilities);
  return {
    state: runtimeState(first(item, "state", "status")),
    label: optionalString(item.label) ?? fallbackLabel,
    level: optionalNumber(first(item, "level", "input_level", "inputLevel")),
    detail: optionalString(item.detail),
    ...(item.reason !== undefined ? { reason: optionalString(item.reason) } : {}),
    decision: optionalString(item.decision),
    errorClass: optionalString(first(item, "error_class", "errorClass")),
    ...(first(item, "job_id", "jobId") !== undefined ? { jobId: optionalString(first(item, "job_id", "jobId")) } : {}),
    ...(first(item, "topic_id", "topicId") !== undefined ? { topicId: optionalString(first(item, "topic_id", "topicId")) } : {}),
    ...(first(item, "analysis_basis_revision", "analysisBasisRevision") !== undefined ? { analysisBasisRevision: optionalNumber(first(item, "analysis_basis_revision", "analysisBasisRevision")) } : {}),
    ...(first(item, "input_transcript_seq", "inputTranscriptSeq") !== undefined ? { inputTranscriptSeq: optionalNumber(first(item, "input_transcript_seq", "inputTranscriptSeq")) } : {}),
    ...(first(item, "last_semantic_seq", "lastSemanticSeq") !== undefined ? { lastSemanticSeq: optionalNumber(first(item, "last_semantic_seq", "lastSemanticSeq")) } : {}),
    ...(first(item, "understanding_status", "understandingStatus") !== undefined ? { understandingStatus: parseUnderstandingStatus(first(item, "understanding_status", "understandingStatus")) } : {}),
    capabilities: rawCapabilities
      ? Object.fromEntries(Object.entries(rawCapabilities).map(([key, capability]) => [
        key,
        parseIndicator(capability, key),
      ]))
      : undefined,
  };
}

export function parseCaptureSummary(value: unknown): MeetingCaptureSummary | undefined {
  const item = optionalRecord(value);
  if (!item) return undefined;
  const rawState = first(item, "state");
  const state: MeetingCaptureSummary["state"] = rawState === "active" || rawState === "recoverable" || rawState === "inactive"
    ? rawState
    : "inactive";
  return {
    state,
    activeTrackCount: optionalNumber(first(item, "active_track_count", "activeTrackCount")) ?? 0,
    trackCount: optionalNumber(first(item, "track_count", "trackCount")) ?? 0,
    lastHeartbeatAtMs: optionalNumber(first(item, "last_heartbeat_at_ms", "lastHeartbeatAtMs")),
    leaseUntilMs: optionalNumber(first(item, "lease_until_ms", "leaseUntilMs")),
  };
}

export function parseRuntime(source: JsonRecord): MeetingRuntime {
  const runtime = optionalRecord(first(source, "runtime", "meeting_status", "meetingStatus", "status")) ?? {};
  const phase = first(runtime, "phase", "meeting_phase", "meetingPhase");
  return {
    phase: phase === "live" || phase === "ending" || phase === "ended" ? phase : "unknown",
    capture: parseCaptureSummary(first(runtime, "capture", "capture_state", "captureState")),
    recording: parseIndicator(first(runtime, "recording", "recording_status", "recordingStatus"), "录音状态待读取"),
    input: parseIndicator(first(runtime, "input", "input_status", "inputStatus"), "输入状态待读取"),
    ai: parseIndicator(first(runtime, "ai", "ai_status", "aiStatus"), "AI 状态待读取"),
    elapsedMs: optionalNumber(first(runtime, "elapsed_ms", "elapsedMs")),
  };
}
