import { parseDocumentSources } from "./sourceEvidence";
import { parseCoachUiRenderReceipt } from "../domain/coachUiRenderReceipt";
import { isLocalReflexCoachProjection } from "../domain/events";
import type {
  ActivePartial,
  ActionItemProjection,
  ApproachCard,
  ApproachReview,
  AudioChunk,
  CoachDueWorkItem,
  CoachHistoryEntry,
  CoachDecisionProjection,
  CoachDecisionOrigin,
  CoachDecisionStatus,
  DataGovernanceSettings,
  DataRetentionPolicy,
  DecisionCandidate,
  EvidenceSpan,
  EventsPage,
  FollowUpProjection,
  FormalAiProvenance,
  MeetingAudio,
  MeetingAudioSummary,
  MeetingCaptureSummary,
  MeetingFactStatus,
  MeetingEvent,
  MeetingHistory,
  MeetingHistoryPage,
  MeetingHistoryItem,
  ImportJob,
  ImportJobStage,
  LocalReflexKind,
  LiveAnalysisProfile,
  MeetingCorrectionMode,
  MeetingRuntime,
  MeetingSpeaker,
  MeetingSnapshot,
  MinutesArtifact,
  OpenQuestionProjection,
  PiCoachingPackage,
  RecentContextEntry,
  RiskProjection,
  ReviewJob,
  ReviewJobKind,
  ReviewJobs,
  ReviewDocument,
  ReviewDocumentKind,
  ReviewDocumentRevision,
  ReviewDocuments,
  ReviewDocumentSource,
  MeetingTitleSource,
  RuntimeIndicator,
  RuntimeState,
  Suggestion,
  SuggestionFeedback,
  SuggestionStatus,
  SemanticParagraph,
  TopicProjection,
  TranscriptPage,
  TranscriptSegment,
} from "../domain/events";
import { parseCoachAgentMetrics } from "../domain/coachAgentMetrics";

type JsonRecord = Record<string, unknown>;

export class ContractError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ContractError";
  }
}

export type AudioTrackId = "microphone" | "system_audio";

export type ProviderProbeStatus = "not_run" | "probing" | "succeeded" | "failed";

export interface ProviderProbeUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface ProviderProbeResult {
  operational: true;
  probe_kind: "pi_tool_call";
  tool_call_ready: true;
  realtime_ready: boolean;
  probe_latency_ms: number;
  realtime_cutoff_ms: number;
  usage: ProviderProbeUsage;
  cached: boolean;
}

export interface RealtimeProviderCircuitStatus {
  state: "closed" | "open" | "half_open";
  reason: string;
  failure_count: number;
  retry_after_ms: number;
  half_open: boolean;
  identity_generation: number;
  last_failure_class: string | null;
}

export type ProviderLaneName = "answer" | "pi_realtime" | "pi_deep" | "direct_semantic" | "correction";
export interface ProviderLaneStatus {
  configured: boolean;
  enabled: boolean;
  model: string | null;
  model_source: string | null;
  transport: string;
  circuit_status: "closed" | "open" | "half_open" | "not_applicable" | "unknown";
  circuit: RealtimeProviderCircuitStatus | null;
  admission_group: string | null;
  active_count: number | null;
  pending_count: number | null;
  max_active: number | null;
  probe_scope: "realtime_model_tool_call" | "not_probed";
  probe_status: ProviderProbeStatus;
  last_result: {
    outcome: string;
    http_status: number | null;
    age_ms: number;
    scope: "process_history";
    configuration_match: "unknown";
  } | null;
}
export type ProviderLaneStatuses = Partial<Record<ProviderLaneName, ProviderLaneStatus>>;

export interface ProviderStatus {
  configured: boolean;
  runtime_synced: boolean;
  text_probe_status?: ProviderProbeStatus;
  probe_status: ProviderProbeStatus;
  model: string | null;
  realtime_model?: string | null;
  realtime_model_source?: string | null;
  realtime_model_explicit?: boolean;
  realtime_model_warning?: string | null;
  correction_model?: string | null;
  correction_model_source?: string | null;
  correction_model_explicit?: boolean;
  correction_model_warning?: string | null;
  operational: boolean | null;
  realtime_ready: boolean | null;
  probe_latency_ms: number | null;
  probe_usage: ProviderProbeUsage | null;
  realtime_cutoff_ms: number;
  realtime_circuit?: RealtimeProviderCircuitStatus | null;
  provider_lanes?: ProviderLaneStatuses;
}

export interface AsrRuntimeStatus {
  legacyFunasrVisible?: boolean;
  lazyLoading?: boolean;
  residentEnabled: boolean | null;
  onlineReady: boolean | null;
  offlinePolicy: "prewarm" | "on_demand" | "online_only" | null;
  offlineReady: boolean | null;
}

/** Unknown/older contracts remain unknown, never a positive readiness claim. */
export function parseAsrRuntimeStatus(value: unknown): AsrRuntimeStatus | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const row = value as JsonRecord;
  if (row.schema_version !== "asr_runtime_status.v1" || typeof row.resident_enabled !== "boolean") return null;
  const record = (item: unknown): JsonRecord => item && typeof item === "object" && !Array.isArray(item) ? item as JsonRecord : {};
  const ready = (item: unknown): boolean | null => {
    const worker = record(item);
    const values = [worker.spawned, worker.process_running, worker.process_ready];
    if (values.some((part) => part === false)) return false;
    return values.every((part) => part === true) ? true : null;
  };
  const offline = record(row.offline_refinement);
  const capability = record(offline.capability);
  const policy = record(capability.realtime_policy).mode;
  return {
    ...(row.legacy_funasr_visible === true && { legacyFunasrVisible: true }),
    lazyLoading: row.lazy_loading === true,
    residentEnabled: row.resident_enabled,
    onlineReady: ready(row.resident),
    offlinePolicy: policy === "prewarm" || policy === "on_demand" || policy === "online_only" ? policy : null,
    offlineReady: capability.status === "unavailable" ? false : ready(offline.worker),
  };
}

export interface MeetingCorrectionCapability {
  requestedMode: MeetingCorrectionMode;
  effectiveMode: MeetingCorrectionMode;
  recommendedMode: MeetingCorrectionMode;
  fallbackReason: string | null;
  localRefinement: { available: boolean; workerReady: boolean; recoveryRequired: boolean; lastErrorCode: string | null; reason: string | null };
  memory: {
    checked: boolean;
    commitAvailableBytes: number | null;
    physicalAvailableBytes: number | null;
    totalPhysicalBytes: number | null;
    requiredCommitBytes: number;
    requiredPhysicalBytes: number;
    profile: string;
    sampledAtMs: number | null;
  };
  llmCorrection: { enabled: boolean; configured: boolean };
}

export function parseMeetingCorrectionMode(value: unknown): MeetingCorrectionMode {
  if (value === undefined) return "local_and_llm";
  if (value === "local_and_llm" || value === "llm_only") return value;
  throw new ContractError("本场校对模式格式错误，请重新读取会议准备。");
}

/** Resource checks must be explicit; missing or future contracts cannot imply readiness. */
export function parseMeetingCorrectionCapability(value: unknown): MeetingCorrectionCapability | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const row = value as JsonRecord;
  if (row.schema_version !== "meeting_correction_capability.v1") return null;
  const record = (item: unknown): JsonRecord => item && typeof item === "object" && !Array.isArray(item) ? item as JsonRecord : {};
  const local = record(row.local_refinement), memory = record(row.memory), llm = record(row.llm_correction);
  const mode = (item: unknown): item is MeetingCorrectionMode => item === "local_and_llm" || item === "llm_only";
  const bytes = (item: unknown): item is number => typeof item === "number" && Number.isFinite(item) && item >= 0;
  const nullableNumber = (item: unknown): number | null => bytes(item) ? item : null;
  if (!mode(row.requested_mode) || !mode(row.effective_mode) || !mode(row.recommended_mode)
    || typeof local.available !== "boolean" || typeof local.worker_ready !== "boolean"
    || typeof memory.checked !== "boolean" || !bytes(memory.required_commit_bytes) || !bytes(memory.required_physical_bytes)
    || typeof llm.enabled !== "boolean" || typeof llm.configured !== "boolean") return null;
  return {
    requestedMode: row.requested_mode, effectiveMode: row.effective_mode, recommendedMode: row.recommended_mode,
    fallbackReason: typeof row.fallback_reason === "string" ? row.fallback_reason : null,
    localRefinement: { available: local.available, workerReady: local.worker_ready, recoveryRequired: local.recovery_required === true,
      lastErrorCode: typeof local.last_error_code === "string" ? local.last_error_code : null, reason: typeof local.reason === "string" ? local.reason : null },
    memory: {
      checked: memory.checked, commitAvailableBytes: nullableNumber(memory.commit_available_bytes),
      physicalAvailableBytes: nullableNumber(memory.physical_available_bytes), totalPhysicalBytes: nullableNumber(memory.total_physical_bytes),
      requiredCommitBytes: memory.required_commit_bytes, requiredPhysicalBytes: memory.required_physical_bytes,
      profile: typeof memory.profile === "string" ? memory.profile : "", sampledAtMs: nullableNumber(memory.sampled_at_ms),
    },
    llmCorrection: { enabled: llm.enabled, configured: llm.configured },
  };
}

export function asrPreparationBlocker(
  status: AsrRuntimeStatus | null,
  capability?: MeetingCorrectionCapability | null,
  mode = capability?.effectiveMode,
): string | null {
  if (capability?.effectiveMode === "local_and_llm" && !capability.localRefinement.available) {
    return capability.localRefinement.reason === "asr_resource_probe_failed"
      ? "暂时无法确认本地精修可用内存，请重新检查识别状态，或选择轻量转写。"
      : "本地精修暂不可用，请重新检查识别状态，或选择轻量转写。";
  }
  if (status?.residentEnabled !== true) return null;
  if (!status.lazyLoading && status.onlineReady === false) return "本地识别尚未准备完成：实时识别进程尚未就绪，请稍后重新检查识别状态。";
  if (mode === "llm_only") return null;
  if (capability?.localRefinement.workerReady === true) return null;
  if (status.offlinePolicy === "prewarm" && status.offlineReady === false) return "本地识别尚未准备完成，请先准备离线识别，再开始会议。";
  return null;
}

export interface DesktopProviderStatusLike {
  configured?: boolean;
  runtime_synced?: boolean;
  probe_status?: ProviderProbeStatus;
  model?: string | null;
  realtime_model?: string | null;
  realtime_model_source?: string | null;
  realtime_model_explicit?: boolean;
  realtime_model_warning?: string | null;
  correction_model?: string | null;
  correction_model_source?: string | null;
  correction_model_explicit?: boolean;
  correction_model_warning?: string | null;
  operational?: boolean | null;
  realtime_ready?: boolean | null;
  probe_latency_ms?: number | null;
  probe_usage?: ProviderProbeUsage | null;
  realtime_cutoff_ms?: number | null;
  realtime_circuit?: RealtimeProviderCircuitStatus | null;
  provider_lanes?: ProviderLaneStatuses;
}

export const DEFAULT_PROVIDER_REALTIME_CUTOFF_MS = 2_500;

export type AudioTrackStatus =
  | "active"
  | "ready"
  | "failed"
  | "sealed"
  | "exporting"
  | "interrupted"
  | "missing"
  | "unknown"
  | (string & {});

export type MeetingAudioOverallStatus =
  | "recording"
  | "saved"
  | "assembling"
  | "failed"
  | "partial_failure"
  | "unknown";

export interface MeetingAudioTrackState {
  trackId: AudioTrackId;
  source: AudioTrackId;
  epoch: number;
  status: AudioTrackStatus;
  durationMs: number;
  chunkCount: number;
  fileSizeBytes: number;
  playbackUrl: string | null;
  errorClass: string | null;
  firstSequence: number | null;
  lastSequence: number | null;
  firstTimestampMs: number | null;
  lastTimestampMs: number | null;
}

export interface MeetingAudioDerivedSource {
  trackId: AudioTrackId;
  epoch: number;
  outputSha256: string | null;
}

export interface MeetingAudioDerivedAsset {
  assetId: string;
  meetingId: string;
  kind: string;
  derivation: string;
  status: AudioTrackStatus;
  durationMs: number;
  fileSizeBytes: number;
  playbackUrl: string | null;
  sources: MeetingAudioDerivedSource[];
  remoteUploadUsed: boolean;
  retentionPolicy: string | null;
}

export interface MeetingAudioWithTracks extends MeetingAudio {
  overallStatus: MeetingAudioOverallStatus;
  expectedTracks: AudioTrackId[];
  trackStates: MeetingAudioTrackState[];
  derivedAssets: MeetingAudioDerivedAsset[];
  mixedCreateUrl: string | null;
}

function record(value: unknown, field = "response"): JsonRecord {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new ContractError(`${field} must be an object`);
  }
  return value as JsonRecord;
}

function optionalRecord(value: unknown): JsonRecord | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as JsonRecord)
    : null;
}

function requiredString(value: unknown, field: string): string {
  if (typeof value !== "string" || !value.trim()) throw new ContractError(`${field} must be a non-empty string`);
  return value.trim();
}

function optionalString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function requiredNumber(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new ContractError(`${field} must be a number`);
  return value;
}

function optionalNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function nullableString(value: unknown, field: string): string | null {
  if (value === null) return null;
  if (typeof value !== "string" || !value.trim()) {
    throw new ContractError(`${field} must be null or a non-empty string`);
  }
  return value.trim();
}

function nullableConfidence(value: unknown, field: string): number | null {
  if (value === null) return null;
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 1) {
    throw new ContractError(`${field} must be null or a number between 0 and 1`);
  }
  return value;
}

function nonNegativeInteger(value: unknown, field: string, fallback = 0): number {
  if (value === undefined || value === null) return fallback;
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
    throw new ContractError(`${field} must be a non-negative integer`);
  }
  return value;
}

function optionalBoolean(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function optionalProviderProbeUsage(value: unknown): ProviderProbeUsage | null {
  if (value === undefined || value === null) return null;
  const usage = record(value, "provider status.probe_usage");
  const promptTokens = nonNegativeInteger(usage.prompt_tokens, "provider status.probe_usage.prompt_tokens");
  const completionTokens = nonNegativeInteger(usage.completion_tokens, "provider status.probe_usage.completion_tokens");
  const totalTokens = nonNegativeInteger(usage.total_tokens, "provider status.probe_usage.total_tokens");
  if (totalTokens <= 0 || totalTokens !== promptTokens + completionTokens) {
    throw new ContractError("provider status.probe_usage is inconsistent");
  }
  return {
    prompt_tokens: promptTokens,
    completion_tokens: completionTokens,
    total_tokens: totalTokens,
  };
}

export function parseProviderProbeResult(value: unknown): ProviderProbeResult {
  const source = record(value, "provider probe result");
  if (source.ok !== true || source.operational !== true) {
    throw new ContractError("provider probe did not report an operational success");
  }
  if (source.probe_kind !== "pi_tool_call" || source.tool_call_ready !== true) {
    throw new ContractError("provider probe did not prove Pi tool-call readiness");
  }
  const probeLatencyMs = nonNegativeInteger(
    source.probe_latency_ms,
    "provider probe result.probe_latency_ms",
  );
  const realtimeCutoffMs = nonNegativeInteger(
    source.realtime_cutoff_ms,
    "provider probe result.realtime_cutoff_ms",
  );
  const usage = optionalProviderProbeUsage(source.usage);
  if (realtimeCutoffMs <= 0 || usage === null || typeof source.realtime_ready !== "boolean") {
    throw new ContractError("provider probe result is missing readiness evidence");
  }
  const realtimeReady = probeLatencyMs <= realtimeCutoffMs;
  if (source.realtime_ready !== realtimeReady) {
    throw new ContractError("provider probe readiness contradicts its latency evidence");
  }
  return {
    operational: true,
    probe_kind: "pi_tool_call",
    tool_call_ready: true,
    realtime_ready: realtimeReady,
    probe_latency_ms: probeLatencyMs,
    realtime_cutoff_ms: realtimeCutoffMs,
    usage,
    cached: source.cached === true,
  };
}

function optionalRealtimeProviderCircuit(value: unknown): RealtimeProviderCircuitStatus | null {
  if (value === undefined || value === null) return null;
  const source = record(value, "provider status.realtime_circuit");
  const state = String(source.state ?? "");
  if (!["closed", "open", "half_open"].includes(state)) {
    throw new ContractError("provider status.realtime_circuit.state is invalid");
  }
  if (typeof source.reason !== "string" || !source.reason.trim()) {
    throw new ContractError("provider status.realtime_circuit.reason must be a string");
  }
  if (typeof source.half_open !== "boolean") {
    throw new ContractError("provider status.realtime_circuit.half_open must be a boolean");
  }
  return {
    state: state as RealtimeProviderCircuitStatus["state"],
    reason: source.reason.trim(),
    failure_count: nonNegativeInteger(
      source.failure_count,
      "provider status.realtime_circuit.failure_count",
    ),
    retry_after_ms: nonNegativeInteger(
      source.retry_after_ms,
      "provider status.realtime_circuit.retry_after_ms",
    ),
    half_open: source.half_open,
    identity_generation: nonNegativeInteger(
      source.identity_generation,
      "provider status.realtime_circuit.identity_generation",
    ),
    last_failure_class: optionalString(source.last_failure_class),
  };
}

function optionalProviderLanes(value: unknown): ProviderLaneStatuses | undefined {
  if (value === undefined || value === null) return undefined;
  const source = record(value, "provider lanes");
  const lanes: ProviderLaneStatuses = {};
  for (const name of ["answer", "pi_realtime", "pi_deep", "direct_semantic", "correction"] as const) {
    if (source[name] === undefined) continue;
    const lane = record(source[name], `provider lane ${name}`);
    if (typeof lane.configured !== "boolean" || typeof lane.enabled !== "boolean") throw new ContractError("provider lane configuration is invalid");
    if (!["closed", "open", "half_open", "not_applicable", "unknown"].includes(String(lane.circuit_status))) throw new ContractError("provider lane circuit status is invalid");
    if (!["not_run", "probing", "succeeded", "failed"].includes(String(lane.probe_status))) throw new ContractError("provider lane probe status is invalid");
    if (!["realtime_model_tool_call", "not_probed"].includes(String(lane.probe_scope))) throw new ContractError("provider lane probe scope is invalid");
    const count = (value: unknown) => value === undefined || value === null ? null : nonNegativeInteger(value, "provider lane count");
    let last: ProviderLaneStatus["last_result"] = null;
    if (lane.last_result !== undefined && lane.last_result !== null) {
      const result = record(lane.last_result, "provider lane last result");
      if (!["success", "timeout", "rate_limit", "provider_5xx", "transport_error", "cancelled", "validation_error", "failed"].includes(String(result.outcome))
        || result.scope !== "process_history" || result.configuration_match !== "unknown") throw new ContractError("provider lane last result is invalid");
      const httpStatus = count(result.http_status);
      if (httpStatus !== null && (httpStatus < 100 || httpStatus > 599)) throw new ContractError("provider lane HTTP status is invalid");
      last = { outcome: String(result.outcome), http_status: httpStatus, age_ms: nonNegativeInteger(result.age_ms, "provider lane result age"), scope: "process_history", configuration_match: "unknown" };
    }
    lanes[name] = {
      configured: lane.configured, enabled: lane.enabled, model: optionalString(lane.model), model_source: optionalString(lane.model_source),
      transport: optionalString(lane.transport) ?? "unknown", circuit_status: lane.circuit_status as ProviderLaneStatus["circuit_status"],
      circuit: optionalRealtimeProviderCircuit(lane.circuit), admission_group: optionalString(lane.admission_group),
      active_count: count(lane.active_count), pending_count: count(lane.pending_count), max_active: count(lane.max_active),
      probe_scope: lane.probe_scope as ProviderLaneStatus["probe_scope"], probe_status: lane.probe_status as ProviderProbeStatus, last_result: last,
    };
  }
  return lanes;
}

export function parseProviderStatus(value: unknown): ProviderStatus {
  const source = record(value, "provider status");
  const probeStatus = source.probe_status;
  if (typeof source.configured !== "boolean") {
    throw new ContractError("provider status.configured must be a boolean");
  }
  if (typeof source.runtime_synced !== "boolean") {
    throw new ContractError("provider status.runtime_synced must be a boolean");
  }
  if (!["not_run", "probing", "succeeded", "failed"].includes(String(probeStatus))) {
    throw new ContractError("provider status.probe_status is invalid");
  }
  const operational = optionalBoolean(source.operational);
  const realtimeReady = optionalBoolean(source.realtime_ready);
  const probeLatencyMs = source.probe_latency_ms === undefined || source.probe_latency_ms === null
    ? null
    : nonNegativeInteger(source.probe_latency_ms, "provider status.probe_latency_ms");
  const realtimeCutoffMs = source.realtime_cutoff_ms === undefined || source.realtime_cutoff_ms === null
    ? DEFAULT_PROVIDER_REALTIME_CUTOFF_MS
    : nonNegativeInteger(source.realtime_cutoff_ms, "provider status.realtime_cutoff_ms");
  const probeUsage = optionalProviderProbeUsage(source.probe_usage);
  const circuit = optionalRealtimeProviderCircuit(source.realtime_circuit);
  if (probeStatus === "succeeded" && realtimeReady !== null && (
    operational !== true
    || realtimeCutoffMs <= 0
    || probeLatencyMs === null
    || probeUsage === null
  )) {
    throw new ContractError("provider status readiness is missing probe evidence");
  }
  if (realtimeReady === true && (
    probeStatus !== "succeeded"
    || operational !== true
    || probeLatencyMs === null
    || probeLatencyMs > realtimeCutoffMs
      || probeUsage === null
  )) {
    throw new ContractError("provider status.realtime_ready requires a valid in-window probe");
  }
  if (probeStatus === "succeeded" && realtimeReady !== null && probeLatencyMs !== null) {
    const derivedRealtimeReady = probeLatencyMs <= realtimeCutoffMs;
    if (realtimeReady !== derivedRealtimeReady && !(realtimeReady === false && circuit && circuit.state !== "closed")) {
      throw new ContractError("provider status readiness contradicts its latency evidence");
    }
  }
  return {
    configured: source.configured,
    runtime_synced: source.runtime_synced,
    text_probe_status: ["not_run", "probing", "succeeded", "failed"].includes(String(source.text_probe_status))
      ? source.text_probe_status as ProviderProbeStatus : undefined,
    probe_status: probeStatus as ProviderProbeStatus,
    model: optionalString(source.model),
    realtime_model: optionalString(source.realtime_model) ?? optionalString(source.model),
    realtime_model_source: optionalString(source.realtime_model_source),
    realtime_model_explicit: optionalBoolean(source.realtime_model_explicit) ?? undefined,
    realtime_model_warning: optionalString(source.realtime_model_warning),
    correction_model: optionalString(source.correction_model) ?? optionalString(source.model),
    correction_model_source: optionalString(source.correction_model_source),
    correction_model_explicit: optionalBoolean(source.correction_model_explicit) ?? undefined,
    correction_model_warning: optionalString(source.correction_model_warning),
    operational: probeStatus === "failed" ? false : operational,
    realtime_ready: probeStatus === "failed" ? false : realtimeReady,
    probe_latency_ms: probeStatus === "succeeded" ? probeLatencyMs : null,
    probe_usage: probeStatus === "succeeded" ? probeUsage : null,
    realtime_cutoff_ms: realtimeCutoffMs || DEFAULT_PROVIDER_REALTIME_CUTOFF_MS,
    realtime_circuit: circuit,
    ...(source.provider_lanes === undefined ? {} : { provider_lanes: optionalProviderLanes(source.provider_lanes) }),
  };
}

export function reconcileProviderStatus(
  desktop: DesktopProviderStatusLike | null,
  runtime: ProviderStatus | null,
): ProviderStatus {
  if (!desktop) {
    return runtime ?? {
      configured: false,
      runtime_synced: false,
      probe_status: "not_run",
      model: null,
      realtime_model: null,
      realtime_model_source: "not_configured",
      realtime_model_explicit: false,
      realtime_model_warning: null,
      correction_model: null,
      correction_model_source: "not_configured",
      correction_model_explicit: false,
      correction_model_warning: null,
      operational: null,
      realtime_ready: null,
      probe_latency_ms: null,
      probe_usage: null,
      realtime_cutoff_ms: DEFAULT_PROVIDER_REALTIME_CUTOFF_MS,
      realtime_circuit: null,
    };
  }
  const configured = desktop.configured === true;
  const model = typeof desktop.model === "string" && desktop.model.trim()
    ? desktop.model.trim()
    : runtime?.model ?? null;
  const realtimeModel = typeof desktop.realtime_model === "string" && desktop.realtime_model.trim()
    ? desktop.realtime_model.trim()
    : model ?? null;
  const realtimeModelSource = desktop.realtime_model_source
    ?? runtime?.realtime_model_source
    ?? (configured ? "general_model_fallback" : "not_configured");
  const realtimeModelExplicit = desktop.realtime_model_explicit
    ?? runtime?.realtime_model_explicit
    ?? (realtimeModelSource !== "general_model_fallback" && configured);
  const realtimeModelWarning = desktop.realtime_model_warning
    ?? runtime?.realtime_model_warning
    ?? (realtimeModelSource === "general_model_fallback"
      ? "realtime_model_inherits_general_model"
      : null);
  const correctionModel = typeof desktop.correction_model === "string" && desktop.correction_model.trim()
    ? desktop.correction_model.trim()
    : runtime?.correction_model ?? model ?? null;
  const correctionModelSource = desktop.correction_model_source
    ?? runtime?.correction_model_source
    ?? (configured ? "general_model_fallback" : "not_configured");
  const correctionModelExplicit = desktop.correction_model_explicit
    ?? runtime?.correction_model_explicit
    ?? (correctionModelSource !== "general_model_fallback" && configured);
  const correctionModelWarning = desktop.correction_model_warning
    ?? runtime?.correction_model_warning
    ?? (correctionModelSource === "general_model_fallback"
      ? "correction_model_inherits_general_model"
      : null);
  const sameModel = (!runtime?.model || !model || runtime.model === model)
    && (!runtime?.realtime_model || !realtimeModel || runtime.realtime_model === realtimeModel)
    && (!runtime?.correction_model || !correctionModel || runtime.correction_model === correctionModel);
  const sameProvenance = (!runtime?.realtime_model_source
      || runtime.realtime_model_source === realtimeModelSource)
    && (runtime?.realtime_model_explicit === undefined
      || runtime.realtime_model_explicit === realtimeModelExplicit)
    && (!runtime?.correction_model_source
      || runtime.correction_model_source === correctionModelSource)
    && (runtime?.correction_model_explicit === undefined
      || runtime.correction_model_explicit === correctionModelExplicit);
  const runtimeSynced = configured
    && desktop.runtime_synced === true
    && (runtime === null || runtime.runtime_synced === true)
    && sameModel
    && sameProvenance;
  const probeStatus = runtimeSynced
    ? runtime?.probe_status ?? desktop.probe_status ?? "not_run"
    : "not_run";
  const probeSucceeded = probeStatus === "succeeded";
  const probeFailed = probeStatus === "failed";
  return {
    configured,
    runtime_synced: runtimeSynced,
    text_probe_status: runtimeSynced ? runtime?.text_probe_status : "not_run",
    probe_status: probeStatus,
    model,
    realtime_model: realtimeModel,
    realtime_model_source: realtimeModelSource,
    realtime_model_explicit: realtimeModelExplicit,
    realtime_model_warning: realtimeModelWarning,
    correction_model: correctionModel,
    correction_model_source: correctionModelSource,
    correction_model_explicit: correctionModelExplicit,
    correction_model_warning: correctionModelWarning,
    operational: probeFailed
      ? false
      : probeSucceeded ? runtime?.operational ?? desktop.operational ?? null : null,
    realtime_ready: probeFailed
      ? false
      : probeSucceeded ? runtime?.realtime_ready ?? desktop.realtime_ready ?? null : null,
    probe_latency_ms: probeSucceeded
      ? runtime?.probe_latency_ms ?? desktop.probe_latency_ms ?? null
      : null,
    probe_usage: probeSucceeded
      ? runtime?.probe_usage ?? desktop.probe_usage ?? null
      : null,
    realtime_cutoff_ms: runtime?.realtime_cutoff_ms
      ?? desktop.realtime_cutoff_ms
      ?? DEFAULT_PROVIDER_REALTIME_CUTOFF_MS,
    realtime_circuit: runtimeSynced
      ? runtime?.realtime_circuit ?? desktop.realtime_circuit ?? null
      : null,
    ...(runtimeSynced && (runtime?.provider_lanes ?? desktop.provider_lanes)
      ? { provider_lanes: runtime?.provider_lanes ?? desktop.provider_lanes } : {}),
  };
}

function boundedProgress(value: unknown): number | null {
  const parsed = optionalNumber(value);
  if (parsed === null) return null;
  return Math.min(100, Math.max(0, parsed <= 1 ? parsed * 100 : parsed));
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string" && Boolean(item.trim())) : [];
}

function first(source: JsonRecord, ...keys: string[]): unknown {
  for (const key of keys) if (key in source) return source[key];
  return undefined;
}

function recoveryProvenance(value: unknown): TranscriptSegment["recoveryProvenance"] {
  if (value === undefined || value === null) return undefined;
  const x = record(value, "recovery_provenance");
  if ((x.track !== "microphone" && x.track !== "system_audio") || x.timing !== "whole_audio_range" || x.recognition !== "local_batch_asr" || x.correction !== "not_requested" || typeof x.user_edited !== "boolean") throw new ContractError("补识别来源格式无效");
  const int = (raw: unknown) => { if (typeof raw !== "number" || !Number.isSafeInteger(raw) || raw < 0) throw new ContractError("补识别来源范围无效"); return raw; };
  const hash = (raw: unknown) => { if (typeof raw !== "string" || !/^[a-f0-9]{64}$/i.test(raw)) throw new ContractError("补识别来源摘要无效"); return raw; };
  const startSample = int(x.start_sample), endSample = int(x.end_sample), candidateVersion = int(x.candidate_version);
  if (endSample <= startSample || candidateVersion < 1) throw new ContractError("补识别来源版本或范围无效");
  return { jobId: requiredString(x.job_id, "recovery_provenance.job_id"), track: x.track, epoch: int(x.epoch), startSample, endSample,
    audioDigest: hash(x.audio_digest), coverageDigest: hash(x.coverage_digest), candidateVersion, timing: x.timing, recognition: x.recognition, correction: x.correction, userEdited: x.user_edited };
}

export function parseLiveAnalysisProfile(value: unknown): LiveAnalysisProfile {
  // Existing meetings without the new field retain their original answering mode.
  if (value === undefined) return "legacy";
  if (value === "participation" || value === "legacy") return value;
  throw new ContractError("本场帮助方式无效，请刷新会议状态；不会自动切换分析方式。");
}

function parseSegment(value: unknown, index: number): TranscriptSegment {
  const item = record(value, `segments[${index}]`);
  const text = requiredString(item.text, `segments[${index}].text`);
  return {
    meetingId: requiredString(first(item, "meeting_id", "meetingId"), `segments[${index}].meeting_id`),
    segmentId: requiredString(first(item, "segment_id", "segmentId"), `segments[${index}].segment_id`),
    finalId: requiredString(first(item, "final_id", "finalId"), `segments[${index}].final_id`),
    transcriptSeq: requiredNumber(first(item, "transcript_seq", "transcriptSeq"), `segments[${index}].transcript_seq`),
    text,
    recoveryJobId: optionalString(first(item, "recovery_job_id", "recoveryJobId")) ?? undefined,
    recoveryProvenance: recoveryProvenance(first(item, "recovery_provenance", "recoveryProvenance")),
    normalizedText: optionalString(first(item, "normalized_text", "normalizedText")) ?? text,
    startedAtMs: optionalNumber(first(item, "started_at_ms", "startedAtMs")),
    endedAtMs: optionalNumber(first(item, "ended_at_ms", "endedAtMs")),
    sourceTrack: optionalString(first(item, "source_track", "sourceTrack")) as TranscriptSegment["sourceTrack"],
    revision: optionalNumber(item.revision) ?? 1,
    evidenceHash: optionalString(first(item, "evidence_hash", "evidenceHash")) ?? "",
    speakerId: optionalString(first(item, "speaker_id", "speakerId")),
    speakerLabel: optionalString(first(item, "speaker_label", "speakerLabel")),
    speakerConfidence: optionalNumber(first(item, "speaker_confidence", "speakerConfidence")),
    speakerAttributionRevision: nonNegativeInteger(
      first(item, "speaker_attribution_revision", "speakerAttributionRevision"),
      `segments[${index}].speaker_attribution_revision`,
    ),
    speakerAttributionSource: optionalString(
      first(item, "speaker_attribution_source", "speakerAttributionSource"),
    ),
    speakerAttributionReason: optionalString(
      first(item, "speaker_attribution_reason", "speakerAttributionReason"),
    ),
    correctionStatus: optionalString(first(item, "correction_status", "correctionStatus")) ?? "pending",
    correctionBeforeText: optionalString(first(item, "correction_before_text", "correctionBeforeText")),
    correctionAfterText: optionalString(first(item, "correction_after_text", "correctionAfterText")),
    correctionErrorClass: optionalString(first(item, "correction_error_class", "correctionErrorClass")),
    correctionUpdatedAtMs: optionalNumber(first(item, "correction_updated_at_ms", "correctionUpdatedAtMs")),
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
  };
}

function parseSemanticParagraph(value: unknown, index: number): SemanticParagraph {
  const item = record(value, `semantic_paragraphs[${index}]`);
  const status = item.status === "stable" ? "stable" : item.status === "active" ? "active" : null;
  if (!status) throw new ContractError(`semantic_paragraphs[${index}].status is unsupported`);
  return {
    meetingId: requiredString(first(item, "meeting_id", "meetingId"), `semantic_paragraphs[${index}].meeting_id`),
    paragraphId: requiredString(first(item, "paragraph_id", "paragraphId"), `semantic_paragraphs[${index}].paragraph_id`),
    revision: optionalNumber(item.revision) ?? 1,
    text: requiredString(item.text, `semantic_paragraphs[${index}].text`),
    startMs: optionalNumber(first(item, "start_ms", "startMs")),
    endMs: optionalNumber(first(item, "end_ms", "endMs")),
    status,
    checkpointIds: strings(first(item, "checkpoint_ids", "checkpointIds")),
    speakerId: optionalString(first(item, "speaker_id", "speakerId")),
    speakerLabel: optionalString(first(item, "speaker_label", "speakerLabel")),
    speakerConfidence: optionalNumber(first(item, "speaker_confidence", "speakerConfidence")),
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
  };
}

export function parseMeetingSpeaker(
  value: unknown,
  fallbackMeetingId = "",
  field = "speaker",
): MeetingSpeaker {
  const item = record(value, field);
  return {
    meetingId: optionalString(first(item, "meeting_id", "meetingId")) ?? fallbackMeetingId,
    speakerId: requiredString(first(item, "speaker_id", "speakerId"), `${field}.speaker_id`),
    speakerLabel: requiredString(first(item, "speaker_label", "speakerLabel"), `${field}.speaker_label`),
    labelSource: (optionalString(first(item, "label_source", "labelSource")) ?? "auto") as MeetingSpeaker["labelSource"],
    labelLocked: Boolean(first(item, "label_locked", "labelLocked")),
    ordinal: requiredNumber(item.ordinal, `${field}.ordinal`),
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
  };
}

export function parseMeetingSpeakers(value: unknown): MeetingSpeaker[] {
  const source = record(value);
  const meetingId = requiredString(first(source, "meeting_id", "meetingId"), "meeting_id");
  if (!Array.isArray(source.speakers)) throw new ContractError("speakers must be an array");
  return source.speakers.map((speaker, index) =>
    parseMeetingSpeaker(speaker, meetingId, `speakers[${index}]`));
}

function parseOptionalSemanticParagraph(value: unknown): SemanticParagraph | null {
  return value === null || value === undefined ? null : parseSemanticParagraph(value, 0);
}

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

function parseReviewDocuments(value: unknown, meetingId: string): ReviewDocuments {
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

function parseTitleSource(value: unknown): MeetingTitleSource {
  return value === "user" || value === "ai" || value === "import" || value === "fallback"
    ? value
    : "unknown";
}

function parseReviewJobs(value: unknown, meetingId: string): ReviewJobs {
  const source = optionalRecord(value);
  if (!source) return {};
  const jobs: ReviewJobs = {};
  for (const kind of ["minutes", "approach", "index"] as const) {
    const parsed = parseReviewJob(source[kind], kind, meetingId);
    if (parsed) jobs[kind] = parsed;
  }
  return jobs;
}

function parseMinutes(value: unknown): MinutesArtifact | null {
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

function parseFormalAi(value: unknown): FormalAiProvenance | null {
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

function parseDecisionCandidate(value: unknown): DecisionCandidate | null {
  return parseFactBase(value);
}

function parseActionItem(value: unknown): ActionItemProjection | null {
  const item = optionalRecord(value);
  const base = parseFactBase(value);
  if (!item || !base) return null;
  return {
    ...base,
    owner: optionalString(first(item, "owner", "owner_name", "ownerName")),
    deadline: optionalString(first(item, "deadline", "due", "due_at", "dueAt")),
  };
}

function parseRisk(value: unknown): RiskProjection | null {
  const item = optionalRecord(value);
  const base = parseFactBase(value);
  if (!item || !base) return null;
  return { ...base, mitigation: optionalString(first(item, "mitigation", "mitigation_text", "mitigationText")) };
}

function factValues(source: JsonRecord, snakeKey: string, camelKey: string): unknown[] {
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

function parseApproach(value: unknown, job: ReviewJob | undefined, identityValue?: unknown): ApproachReview {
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

function parseAudioStatus(value: unknown): MeetingAudioSummary["status"] {
  return value === "recording" || value === "saved" || value === "assembling" || value === "failed" || value === "partial_failure"
    ? value
    : "unknown";
}

function parseMeetingAudioOverallStatus(value: unknown): MeetingAudioOverallStatus {
  return value === "recording" || value === "saved" || value === "assembling"
    || value === "failed" || value === "partial_failure"
    ? value
    : "unknown";
}

function parseAudioTrackId(value: unknown, field: string): AudioTrackId {
  if (value === "microphone" || value === "system_audio") return value;
  throw new ContractError(`${field} must be microphone or system_audio`);
}

function parseAudioTrackStatus(value: unknown): AudioTrackStatus {
  return typeof value === "string" && value.trim() ? value.trim() : "unknown";
}

function parseMeetingAudioTrack(value: unknown, index: number): MeetingAudioTrackState {
  const item = record(value, `track_states[${index}]`);
  return {
    trackId: parseAudioTrackId(first(item, "track_id", "trackId", "track"), `track_states[${index}].track_id`),
    source: parseAudioTrackId(first(item, "source", "track_id", "trackId", "track"), `track_states[${index}].source`),
    epoch: optionalNumber(item.epoch) ?? 0,
    status: parseAudioTrackStatus(item.status),
    durationMs: optionalNumber(first(item, "duration_ms", "durationMs")) ?? 0,
    chunkCount: optionalNumber(first(item, "chunk_count", "chunkCount")) ?? 0,
    fileSizeBytes: optionalNumber(first(item, "file_size_bytes", "fileSizeBytes")) ?? 0,
    playbackUrl: optionalString(first(item, "playback_url", "playbackUrl")),
    errorClass: optionalString(first(item, "error_class", "errorClass")),
    firstSequence: optionalNumber(first(item, "first_sequence", "firstSequence")),
    lastSequence: optionalNumber(first(item, "last_sequence", "lastSequence")),
    firstTimestampMs: optionalNumber(first(item, "first_timestamp_ms", "firstTimestampMs")),
    lastTimestampMs: optionalNumber(first(item, "last_timestamp_ms", "lastTimestampMs")),
  };
}

function parseMeetingAudioDerivedSource(value: unknown, index: number): MeetingAudioDerivedSource {
  const item = record(value, `derived_assets.sources[${index}]`);
  return {
    trackId: parseAudioTrackId(first(item, "track_id", "trackId", "track"), `derived_assets.sources[${index}].track_id`),
    epoch: optionalNumber(item.epoch) ?? 0,
    outputSha256: optionalString(first(item, "output_sha256", "outputSha256")),
  };
}

export function parseMeetingAudioDerivedAsset(value: unknown): MeetingAudioDerivedAsset {
  const item = record(value, "asset");
  const rawSources = first(item, "sources");
  return {
    assetId: requiredString(first(item, "asset_id", "assetId"), "asset.asset_id"),
    meetingId: requiredString(first(item, "meeting_id", "meetingId"), "asset.meeting_id"),
    kind: optionalString(item.kind) ?? "mixed",
    derivation: optionalString(item.derivation) ?? "unknown",
    status: parseAudioTrackStatus(item.status),
    durationMs: optionalNumber(first(item, "duration_ms", "durationMs")) ?? 0,
    fileSizeBytes: optionalNumber(first(item, "file_size_bytes", "fileSizeBytes")) ?? 0,
    playbackUrl: optionalString(first(item, "playback_url", "playbackUrl")),
    sources: Array.isArray(rawSources) ? rawSources.map(parseMeetingAudioDerivedSource) : [],
    remoteUploadUsed: optionalBoolean(first(item, "remote_upload_used", "remoteUploadUsed")) ?? false,
    retentionPolicy: optionalString(first(item, "retention_policy", "retentionPolicy")),
  };
}

function parseAudioSummary(value: unknown): MeetingAudioSummary {
  const item = optionalRecord(value) ?? {};
  return {
    status: parseAudioStatus(item.status),
    chunkCount: optionalNumber(first(item, "chunk_count", "chunkCount")) ?? 0,
    durationMs: optionalNumber(first(item, "duration_ms", "durationMs")) ?? 0,
    fileSizeBytes: optionalNumber(first(item, "file_size_bytes", "fileSizeBytes")) ?? 0,
    tracks: strings(item.tracks),
  };
}

function parseAudioChunk(value: unknown, index: number): AudioChunk {
  const item = record(value, `chunks[${index}]`);
  const status = item.status;
  return {
    track: optionalString(item.track) ?? "",
    epoch: optionalNumber(item.epoch) ?? 0,
    chunkSeq: optionalNumber(first(item, "chunk_seq", "chunkSeq")) ?? 0,
    sampleRateHz: optionalNumber(first(item, "sample_rate_hz", "sampleRateHz")) ?? 0,
    sampleCount: optionalNumber(first(item, "sample_count", "sampleCount")) ?? 0,
    durationMs: optionalNumber(first(item, "duration_ms", "durationMs")) ?? 0,
    fileSizeBytes: optionalNumber(first(item, "file_size_bytes", "fileSizeBytes")) ?? 0,
    status: status === "committed" || status === "missing" || status === "corrupted" ? status : "unknown",
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")),
  };
}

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

function parseSuggestion(value: unknown, index: number): Suggestion {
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

function parseTopic(value: unknown): TopicProjection | null {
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

function parseQuestion(value: unknown, index: number): OpenQuestionProjection | null {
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
  const followUpsRaw = first(item, "likely_follow_ups", "likelyFollowUps");
  if (!Array.isArray(followUpsRaw) || followUpsRaw.length > 2) {
    throw new ContractError("Pi coaching package.likely_follow_ups must be a bounded array");
  }
  const likelyFollowUps = followUpsRaw.map((entry, index) => {
    const followUp = record(entry, `Pi coaching package.likely_follow_ups[${index}]`);
    const question = optionalString(followUp.question);
    const answerAngle = optionalString(first(followUp, "answer_angle", "answerAngle"));
    if (!question || !answerAngle) {
      throw new ContractError(`Pi coaching package.likely_follow_ups[${index}] is incomplete`);
    }
    return { question, answerAngle };
  });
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

function parseFollowUp(value: unknown, metadataValue?: unknown): FollowUpProjection | null {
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
  const evidenceRevisionValue = first(item, "evidence_revision", "evidenceRevision");
  const evidenceRevision = typeof evidenceRevisionValue === "number" && Number.isFinite(evidenceRevisionValue)
    ? evidenceRevisionValue
    : optionalString(evidenceRevisionValue);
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
    ...parseContributionFields(item),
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
    formalAi: parseFormalAi(item),
  };
  return parsed.origin === "local_reflex" && !isLocalReflexCoachProjection(parsed) ? null : parsed;
}

function parseCoachDecision(value: unknown): CoachDecisionProjection | null {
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
    promptProfile: stringField("prompt_profile", "promptProfile"),
    answerId: stringField("answer_id", "answerId"),
    revision: numberField("revision", "revision"),
    triggerType: stringField("trigger_type", "triggerType"),
    userRequest: stringField("user_request", "userRequest"),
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
    ...(agentMetrics ? { agentMetrics } : {}),
  };
}

function parseCoachHistoryEntry(value: unknown, index: number): CoachHistoryEntry | null {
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

function parseCoachDueWorkItem(value: unknown): CoachDueWorkItem | null {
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

function parseRecentContextEntry(value: unknown, index: number): RecentContextEntry | null {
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

function parsePartial(value: unknown): ActivePartial | null {
  const item = optionalRecord(value);
  if (!item) return null;
  const text = optionalString(first(item, "text", "partial_text", "partialText"));
  if (!text) return null;
  return {
    segmentId: optionalString(first(item, "segment_id", "segmentId")) ?? "active-partial",
    text,
    startedAtMs: optionalNumber(first(item, "started_at_ms", "startedAtMs")),
    endedAtMs: optionalNumber(first(item, "ended_at_ms", "endedAtMs")),
    textTruncated: optionalBoolean(first(item, "text_truncated", "textTruncated")) ?? undefined,
    sourceTextCharacters: optionalNumber(first(item, "source_text_characters", "sourceTextCharacters")),
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? Date.now(),
  };
}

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

function parseCaptureSummary(value: unknown): MeetingCaptureSummary | undefined {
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

function parseRuntime(source: JsonRecord): MeetingRuntime {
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
  const knownKeys = new Set([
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
  const unknownDiagnostics = Object.fromEntries(Object.entries(source).filter(([key]) => !knownKeys.has(key)));

  return {
    meetingId,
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
    decisionCandidates: decisionValues
      .map(parseDecisionCandidate)
      .filter((item): item is DecisionCandidate => item !== null),
    actionItems: actionValues
      .map(parseActionItem)
      .filter((item): item is ActionItemProjection => item !== null),
    risks: riskValues
      .map(parseRisk)
      .filter((item): item is RiskProjection => item !== null),
    currentTopic: parseTopic(first(source, "current_topic", "currentTopic")),
    openQuestions: questionValues.map(parseQuestion).filter((item): item is OpenQuestionProjection => item !== null),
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

function parseSpeakerRevisionPayload(
  value: unknown,
  field: string,
  meetingId: string,
  aggregateType: string,
  aggregateId: string,
): JsonRecord {
  const payload = record(value, field);
  if (aggregateType !== "transcript_segment") {
    throw new ContractError(`${field} requires aggregate_type transcript_segment`);
  }
  const payloadMeetingId = requiredString(payload.meeting_id, `${field}.meeting_id`);
  const segmentId = requiredString(payload.segment_id, `${field}.segment_id`);
  if (payloadMeetingId !== meetingId) throw new ContractError(`${field}.meeting_id must match the event`);
  if (segmentId !== aggregateId) throw new ContractError(`${field}.segment_id must match aggregate_id`);

  const attributionRevision = nonNegativeInteger(
    payload.attribution_revision,
    `${field}.attribution_revision`,
    -1,
  );
  if (attributionRevision < 1) {
    throw new ContractError(`${field}.attribution_revision must be a positive integer`);
  }
  const runId = requiredString(payload.run_id, `${field}.run_id`);
  const speakerId = nullableString(payload.speaker_id, `${field}.speaker_id`);
  const speakerLabel = nullableString(payload.speaker_label, `${field}.speaker_label`);
  const speakerConfidence = nullableConfidence(
    payload.speaker_confidence,
    `${field}.speaker_confidence`,
  );
  if (speakerId === null && (speakerLabel !== null || speakerConfidence !== null)) {
    throw new ContractError(`${field} cannot identify or score an unknown speaker`);
  }
  if (speakerId !== null && speakerLabel === null) {
    throw new ContractError(`${field}.speaker_label is required when speaker_id is set`);
  }
  if (speakerId !== null && !/^[A-Za-z0-9._:-]{1,128}$/.test(speakerId)) {
    throw new ContractError(`${field}.speaker_id has an unsupported format`);
  }

  return {
    ...payload,
    meeting_id: payloadMeetingId,
    segment_id: segmentId,
    attribution_revision: attributionRevision,
    run_id: runId,
    speaker_id: speakerId,
    speaker_label: speakerLabel,
    speaker_confidence: speakerConfidence,
    source: requiredString(payload.source, `${field}.source`),
    reason: requiredString(payload.reason, `${field}.reason`),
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

export function parseTranscriptPage(value: unknown): TranscriptPage {
  const source = record(value);
  if (!Array.isArray(source.segments)) throw new ContractError("segments must be an array");
  return {
    meetingId: requiredString(first(source, "meeting_id", "meetingId"), "meeting_id"),
    afterTranscriptSeq: requiredNumber(
      first(source, "after_transcript_seq", "afterTranscriptSeq"),
      "after_transcript_seq",
    ),
    segments: source.segments.map(parseSegment),
    hasMore: optionalBoolean(first(source, "has_more", "hasMore")) ?? false,
    nextAfterTranscriptSeq: requiredNumber(
      first(source, "next_after_transcript_seq", "nextAfterTranscriptSeq"),
      "next_after_transcript_seq",
    ),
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

export function parseMeetingAudio(value: unknown): MeetingAudioWithTracks {
  const source = record(value);
  if (!Array.isArray(source.chunks)) throw new ContractError("chunks must be an array");
  const overallStatus = parseMeetingAudioOverallStatus(source.status);
  const summary = parseAudioSummary(source);
  const expectedTrackValues = first(source, "expected_tracks", "expectedTracks");
  const trackValues = first(source, "track_states", "trackStates");
  const derivedValues = first(source, "derived_assets", "derivedAssets");
  return {
    ...summary,
    meetingId: requiredString(first(source, "meeting_id", "meetingId"), "meeting_id"),
    assembled: optionalBoolean(source.assembled) ?? false,
    playbackUrl: optionalString(first(source, "playback_url", "playbackUrl")),
    format: optionalString(source.format),
    chunks: source.chunks.map(parseAudioChunk),
    status: overallStatus,
    overallStatus,
    expectedTracks: Array.isArray(expectedTrackValues)
      ? expectedTrackValues.map((track, index) => parseAudioTrackId(track, `expected_tracks[${index}]`))
      : summary.tracks.filter((track): track is AudioTrackId => (
        track === "microphone" || track === "system_audio"
      )),
    trackStates: Array.isArray(trackValues) ? trackValues.map(parseMeetingAudioTrack) : [],
    derivedAssets: Array.isArray(derivedValues) ? derivedValues.map(parseMeetingAudioDerivedAsset) : [],
    mixedCreateUrl: optionalString(first(source, "mixed_create_url", "mixedCreateUrl")),
  };
}
import { parseContributionFields } from "../domain/contribution";
