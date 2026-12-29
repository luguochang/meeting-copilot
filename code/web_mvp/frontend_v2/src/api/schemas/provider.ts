import {
  ContractError,
  nonNegativeInteger,
  optionalBoolean,
  optionalString,
  record,
  type JsonRecord,
} from "./common";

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

function probeEvidence(source: JsonRecord, probeStatus: unknown) {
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
  return { operational, realtimeReady, probeLatencyMs, realtimeCutoffMs, probeUsage, circuit };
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
  const { operational, realtimeReady, probeLatencyMs, realtimeCutoffMs, probeUsage, circuit } =
    probeEvidence(source, probeStatus);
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

function unavailableProvider(): ProviderStatus {
  return {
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

function desktopModels(desktop: DesktopProviderStatusLike, runtime: ProviderStatus | null) {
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
  return {
    configured,
    model,
    realtime_model: realtimeModel,
    realtime_model_source: realtimeModelSource,
    realtime_model_explicit: realtimeModelExplicit,
    realtime_model_warning: realtimeModelWarning,
    correction_model: correctionModel,
    correction_model_source: correctionModelSource,
    correction_model_explicit: correctionModelExplicit,
    correction_model_warning: correctionModelWarning,
  };
}

function matchesRuntime(desktop: DesktopProviderStatusLike, runtime: ProviderStatus | null,
  models: ReturnType<typeof desktopModels>) {
  const { configured, model, realtime_model: realtimeModel, correction_model: correctionModel,
    realtime_model_source: realtimeModelSource, realtime_model_explicit: realtimeModelExplicit,
    correction_model_source: correctionModelSource, correction_model_explicit: correctionModelExplicit } = models;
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
  return configured
    && desktop.runtime_synced === true
    && (runtime === null || runtime.runtime_synced === true)
    && sameModel
    && sameProvenance;
}

export function reconcileProviderStatus(
  desktop: DesktopProviderStatusLike | null,
  runtime: ProviderStatus | null,
): ProviderStatus {
  if (!desktop) return runtime ?? unavailableProvider();
  const models = desktopModels(desktop, runtime);
  const runtimeSynced = matchesRuntime(desktop, runtime, models);
  const probeStatus = runtimeSynced
    ? runtime?.probe_status ?? desktop.probe_status ?? "not_run"
    : "not_run";
  const probeSucceeded = probeStatus === "succeeded";
  const probeFailed = probeStatus === "failed";
  return {
    configured: models.configured,
    runtime_synced: runtimeSynced,
    text_probe_status: runtimeSynced ? runtime?.text_probe_status : "not_run",
    probe_status: probeStatus,
    model: models.model,
    realtime_model: models.realtime_model,
    realtime_model_source: models.realtime_model_source,
    realtime_model_explicit: models.realtime_model_explicit,
    realtime_model_warning: models.realtime_model_warning,
    correction_model: models.correction_model,
    correction_model_source: models.correction_model_source,
    correction_model_explicit: models.correction_model_explicit,
    correction_model_warning: models.correction_model_warning,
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
