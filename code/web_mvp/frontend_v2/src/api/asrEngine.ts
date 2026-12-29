import { resolveLocalApiBase } from "./localApiBase";

export const engineNames = {
  sherpa_xasr_960: "X-ASR 960 ms",
  funasr_pytorch: "FunASR",
} as const;

export type AsrEngine = keyof typeof engineNames;
export type EngineAction = "status" | "prepare" | "release" | AsrEngine;

export interface EngineSnapshot {
  legacyFunasrVisible: boolean;
  browserDualTrack?: boolean;
  requested: AsrEngine;
  actual: AsrEngine | null;
  pending: AsrEngine | null;
  status: "idle_unloaded" | "preparing" | "ready" | "failed";
  released: boolean;
  running: boolean;
  inUse: boolean;
  message: string;
}

function engineName(value: unknown): AsrEngine | null {
  return value === "sherpa_xasr_960" || value === "funasr_pytorch" ? value : null;
}

function safeMessage(value: unknown): string {
  if (typeof value !== "string" || !/[\u4e00-\u9fff]/.test(value) || /[\\/]|sk-|bearer\s/i.test(value)) return "";
  return value.slice(0, 150);
}

function parseSnapshot(body: Record<string, unknown>): EngineSnapshot {
  const requested = engineName(body.requested_engine);
  const status = body.status;
  if (!requested || (status !== "idle_unloaded" && status !== "preparing" && status !== "ready" && status !== "failed")) {
    throw new Error("无法确认语音引擎状态，请重新检查。");
  }
  return {
    requested,
    browserDualTrack: body.browser_dual_track === true,
    legacyFunasrVisible: body.legacy_funasr_visible === true,
    actual: engineName(body.actual_engine),
    pending: engineName(body.pending_engine),
    status,
    released: body.released === true,
    running: body.process_running === true,
    inUse: Number(body.active_sessions) > 0,
    message: safeMessage(body.message) || safeMessage(body.fallback_reason),
  };
}

export function engineStatusLabel(engine: EngineSnapshot) {
  switch (engine.status) {
    case "preparing": return "加载中";
    case "ready": return "已就绪";
    case "failed": return "加载失败";
    case "idle_unloaded": return engine.released ? "已释放" : "未加载";
  }
}

export async function requestEngine(action: EngineAction, signal: AbortSignal): Promise<EngineSnapshot> {
  const select = engineName(action);
  const method = select ? "PUT" : action === "status" ? "GET" : "POST";
  const suffix = method === "POST" ? "/" + action : "";
  const base = resolveLocalApiBase(import.meta.env.VITE_API_BASE_URL);
  const controller = new AbortController();
  const abort = () => controller.abort();
  const timer = window.setTimeout(abort, method === "GET" ? 6_000 : select ? 90_000 : 30_000);
  if (signal.aborted) controller.abort();
  signal.addEventListener("abort", abort, { once: true });

  try {
    const response = await fetch(`${base}/providers/asr/engine${suffix}`, {
      method, cache: "no-store", signal: controller.signal,
      headers: {
        Accept: "application/json",
        ...(method !== "GET" && { "x-meeting-copilot-verification": "1" }),
        ...(select && { "Content-Type": "application/json" }),
      },
      body: select ? JSON.stringify({ engine: select }) : undefined,
    }).catch(() => null);
    if (!response) throw new Error("语音服务没有响应，请稍后重试。");
    const body = await response.json().catch(() => null);
    if (!response.ok || !body) {
      throw new Error(safeMessage(body?.detail?.message) || "语音引擎操作失败，请检查本地模型后重试。");
    }
    return parseSnapshot(body);
  } finally {
    window.clearTimeout(timer);
    signal.removeEventListener("abort", abort);
  }
}
