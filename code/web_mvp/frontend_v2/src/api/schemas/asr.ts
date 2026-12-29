import { type MeetingCorrectionMode } from "../../domain/events";
import { ContractError, type JsonRecord } from "./common";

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
