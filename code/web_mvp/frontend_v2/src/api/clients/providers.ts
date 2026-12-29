import { type MeetingCorrectionMode } from "../../domain/events";
import {
  ContractError,
  asrPreparationBlocker,
  parseAsrRuntimeStatus,
  parseMeetingCorrectionCapability,
  parseProviderStatus,
  type AsrRuntimeStatus,
  type MeetingCorrectionCapability,
  type ProviderStatus,
} from "../schema";
import { type LocalCapabilityStatus, type LocalRuntimeCapability, type LocalRuntimeState } from "./contracts";
import { ApiError, apiRecord, apiString, errorMessage, type HttpTransport } from "./http";

function parseLocalCapabilityStatus(value: unknown): LocalCapabilityStatus {
  const item = apiRecord(value, "local capability status");
  const schemaVersion = apiString(item.schema_version, "local capability schema_version");
  if (schemaVersion !== "meeting_copilot.local_capability_status.v1") {
    throw new ContractError("local capability schema_version is unsupported");
  }
  const runtime = item.runtime_capabilities === undefined ? null : apiRecord(item.runtime_capabilities, "runtime capabilities");
  const parseRuntime = (value: unknown): LocalRuntimeCapability => {
    const capability = apiRecord(value, "runtime capability");
    const states: LocalRuntimeState[] = ["ready", "starting", "idle", "available", "disabled", "unavailable", "failed", "unknown"];
    if (!states.includes(capability.state as LocalRuntimeState)) throw new ContractError("runtime capability state is unsupported");
    return {
      available: typeof capability.available === "boolean" ? capability.available : null,
      state: capability.state as LocalRuntimeState,
      source: typeof capability.source === "string" ? capability.source : "unknown",
      reason: typeof capability.reason === "string" ? capability.reason : null,
      processReady: typeof capability.process_ready === "boolean" ? capability.process_ready : null,
      processRunning: typeof capability.process_running === "boolean" ? capability.process_running : null,
      ...(capability.formats && typeof capability.formats === "object" && !Array.isArray(capability.formats)
        ? { formats: Object.fromEntries(Object.entries(capability.formats).filter((entry): entry is [string, boolean] => typeof entry[1] === "boolean")) }
        : {}),
    };
  };
  return {
    schemaVersion,
    platform: apiString(item.platform, "local capability platform"),
    baseAppReady: item.base_app_ready === true,
    installed: item.installed === true,
    packageId: typeof item.package_id === "string" ? item.package_id : null,
    packageVersion: typeof item.package_version === "string" ? item.package_version : null,
    installedAt: typeof item.installed_at === "string" ? item.installed_at : null,
    realtimeAsrReady: item.realtime_asr_ready === true,
    fileAsrReady: item.file_asr_ready === true,
    restartRequired: item.restart_required === true,
    signatureStatus: typeof item.signature_status === "string" ? item.signature_status : null,
    releaseScope: typeof item.release_scope === "string" ? item.release_scope : null,
    downloadPageUrl: typeof item.download_page_url === "string" ? item.download_page_url : null,
    importAvailable: item.import_available === true,
    errors: Array.isArray(item.errors)
      ? item.errors.filter((error): error is string => typeof error === "string")
      : [],
    ...(item.deployment_mode === undefined ? {} : {
      deploymentMode: ["source", "packaged", "desktop"].includes(String(item.deployment_mode))
        ? item.deployment_mode as "source" | "packaged" | "desktop" : "unknown",
    }),
    ...(runtime ? { runtimeCapabilities: {
      realtimeAsr: parseRuntime(runtime.realtime_asr),
      fileAsr: parseRuntime(runtime.file_asr),
      offlineRefinement: parseRuntime(runtime.offline_refinement),
    } } : {}),
  };
}

export async function fetchProviderStatus(signal?: AbortSignal): Promise<ProviderStatus> {
  const response = await fetch("/providers/status", {
    method: "GET",
    headers: { Accept: "application/json" },
    signal,
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(response.status, errorMessage(response.status, body), body);
  return parseProviderStatus(body);
}

// These two local operations do not acquire audio, a meeting lease, or an LLM lane.
async function asrPreparationRequest(path: string, method: "GET" | "POST", signal?: AbortSignal): Promise<{ ok: boolean; body: unknown }> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) controller.abort();
  signal?.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, method === "POST" ? 65_000 : 6_000);
  try {
    const response = await fetch(path, { method, signal: controller.signal, cache: "no-store", headers: {
      Accept: "application/json",
      ...(method === "POST" ? { "x-meeting-copilot-verification": "1" } : {}),
    } });
    return { ok: response.ok, body: await response.json().catch(() => null) };
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
}

export async function fetchAsrRuntimeStatus(signal?: AbortSignal): Promise<AsrRuntimeStatus | null> {
  try {
    const response = await asrPreparationRequest("/providers/asr/runtime", "GET", signal);
    return response.ok ? parseAsrRuntimeStatus(response.body) : null;
  } catch {
    // The older legitimate capture paths retain their existing native BEGIN checks.
    return null;
  }
}

export async function fetchMeetingCorrectionCapability(mode: MeetingCorrectionMode, signal?: AbortSignal, meetingId?: string): Promise<MeetingCorrectionCapability | null> {
  const query = new URLSearchParams({ correction_mode: mode });
  if (meetingId) query.set("meeting_id", meetingId);
  try {
    const response = await asrPreparationRequest(`/providers/asr/correction-capability?${query}`, "GET", signal);
    return response.ok ? parseMeetingCorrectionCapability(response.body) : null;
  } catch { return null; }
}

export async function prepareLocalAsrRefiner(signal?: AbortSignal): Promise<void> {
  let message = "离线识别准备失败，请先重新检查识别状态，再决定是否重新准备。";
  try {
    const response = await asrPreparationRequest("/providers/asr/prewarm", "POST", signal);
    const body = response.body;
    if (!response.ok || !body || typeof body !== "object" || !("ok" in body) || body.ok !== true) {
      const detail = body && typeof body === "object" && "detail" in body ? body.detail : null;
      const code = detail && typeof detail === "object" && "error_code" in detail ? detail.error_code : null;
      const reasons: Record<string, string> = {
        asr_capacity_unavailable: "本机内存资源不足，请释放内存后重新检查识别状态。",
        asr_resource_probe_failed: "暂时无法确认可用内存，请先重新检查识别状态。",
        asr_resource_guard_triggered: "本次准备触发资源保护，请稍后重新检查识别状态。",
        asr_cold_start_busy: "另一个识别模型正在加载，请等待后重新检查识别状态。",
        worker_out_of_memory: "本机内存不足，请释放内存后重新检查识别状态。",
        worker_dependency_load_failed: "本地识别组件加载失败，请修复组件后重新准备。",
        worker_dependency_unavailable: "本地识别组件缺失，请补齐组件后重新准备。",
        worker_model_file_missing: "本地模型文件缺失，请补齐模型后重新准备。",
        worker_model_file_unreadable: "本地模型文件不可读，请检查文件权限后重新准备。",
        worker_checkpoint_load_failed: "本地模型加载失败，请核对模型完整性后重新准备。",
        worker_model_load_failed: "本地模型或参数不兼容，请核对配置后重新准备。",
        worker_start_timeout: "等待启动超时，请先重新检查识别状态，再决定是否重新准备。",
        worker_spawn_failed: "本地识别进程无法启动，请核对运行环境后重新准备。",
        worker_exited_before_ready: "本地识别在准备完成前退出，请核对运行环境后重新准备。",
        worker_exited: "本地识别已退出，请先重新检查识别状态。",
        worker_write_failed: "本地识别连接中断，请先重新检查识别状态。",
        worker_timeout: "本地识别等待超时，请先重新检查识别状态，再决定是否重新准备。",
      };
      if (typeof code === "string" && Object.hasOwn(reasons, code)) message = `离线识别准备失败：${reasons[code]}`;
      throw new Error(message);
    }
  } catch {
    throw new Error(message);
  }
}

export async function checkAsrCapturePreparation(mode?: MeetingCorrectionMode, meetingId?: string): Promise<void> {
  if (mode === "llm_only") {
    const blocker = asrPreparationBlocker(await fetchAsrRuntimeStatus(), null, mode);
    if (blocker) throw new Error(blocker);
    return;
  }
  const [status, capability] = await Promise.all([
    fetchAsrRuntimeStatus(),
    mode ? fetchMeetingCorrectionCapability(mode, undefined, meetingId) : Promise.resolve(undefined),
  ]);
  if (mode && !capability) throw new Error("未取得本场校对模式和资源检查结果，请重新检查识别状态后开始会议。");
  if (mode && capability?.requestedMode !== mode) throw new Error("本场校对模式已变化，请重新读取会议准备后开始。");
  const blocker = asrPreparationBlocker(status, capability);
  if (blocker) throw new Error(blocker);
}

export async function getLocalCapabilities(http: HttpTransport, signal?: AbortSignal): Promise<LocalCapabilityStatus> {
  return parseLocalCapabilityStatus(await http.request("/v2/local-capabilities", { signal }));
}

export async function importLocalCapabilityPackage(
  http: HttpTransport,
  file: File,
  signal?: AbortSignal,
): Promise<LocalCapabilityStatus> {
  const form = new FormData();
  form.append("file", file, file.name);
  return parseLocalCapabilityStatus(await http.request("/v2/local-capabilities/import", {
    method: "POST",
    body: form,
    signal,
  }));
}
