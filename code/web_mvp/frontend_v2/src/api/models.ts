import { resolveLocalApiBase } from "./localApiBase";
import type { AsrEngine } from "./asrEngine";

const statuses = ["not_installed", "uploading", "downloading", "extracting", "verifying", "ready", "failed", "cancelled"] as const;
type ModelStatus = typeof statuses[number];

export type ModelSource = "auto" | "site_mirror" | "official_github";
export interface DownloadLink { id: Exclude<ModelSource, "auto">; url: string }

export interface ModelProgress {
  current_source: DownloadLink["id"] | "local_archive" | null;
  fallback_reason: string;
  model_id: "xasr_960";
  status: ModelStatus;
  stage: string;
  error: string;
  downloaded_bytes: number;
  total_bytes: number;
  percent: number;
  speed_bps: number;
}

export interface ModelCatalog {
  models_dir: string;
  models_dir_locked: boolean;
  active_engine: AsrEngine | null;
  selected_engine: AsrEngine | null;
  model: ModelProgress & {
    sources: DownloadLink[];
    download_bytes: number;
    installed_bytes: number;
    used_bytes: number;
    version: string;
  };
}

function parseEngine(value: unknown): AsrEngine | null {
  return value === "sherpa_xasr_960" || value === "funasr_pytorch" ? value : null;
}

function safeMessage(value: unknown) {
  return typeof value === "string" && /[\u4e00-\u9fff]/.test(value) && !/sk-|bearer\s|https?:/i.test(value)
    ? value.slice(0, 250) : "";
}

const number = (value: unknown) => typeof value === "number" && Number.isFinite(value) ? Math.max(value, 0) : 0;

function manualLinks(value: unknown): DownloadLink[] {
  if (!Array.isArray(value)) return [];
  const links = new Map<DownloadLink["id"], DownloadLink>();
  for (const source of value) {
    if (source?.id !== "site_mirror" && source?.id !== "official_github") continue;
    try {
      const url = new URL(source.url);
      if (url.username || url.password || url.search || url.hash) continue;
      if (url.protocol !== "https:" && !(url.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname))) continue;
      links.set(source.id, { id: source.id, url: url.href });
    } catch { /* An invalid link must not hide the local import option. */ }
  }
  return [...links.values()];
}

function progress(row: Partial<ModelProgress>): ModelProgress {
  if (row?.model_id !== "xasr_960" || !row.status || !statuses.includes(row.status)) {
    throw new Error("无法确认轻量语音模型状态，请刷新。");
  }
  return {
    model_id: row.model_id, status: row.status, stage: row.stage || row.status, error: safeMessage(row.error),
    current_source: row.current_source === "site_mirror" || row.current_source === "official_github"
      || row.current_source === "local_archive" ? row.current_source : null,
    fallback_reason: safeMessage(row.fallback_reason),
    downloaded_bytes: number(row.downloaded_bytes), total_bytes: number(row.total_bytes),
    percent: Math.min(100, number(row.percent)), speed_bps: number(row.speed_bps),
  };
}

async function request(path: string, signal: AbortSignal, method = "GET", data?: Record<string, string> | FormData) {
  const base = resolveLocalApiBase(import.meta.env.VITE_API_BASE_URL);
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal.addEventListener("abort", abort, { once: true });
  if (signal.aborted) abort();
  const timer = window.setTimeout(abort, method === "GET" ? 15000 : data instanceof FormData ? 300000 : 90000);
  try {
    const response = await fetch(base + "/v2/models/" + path, {
      method, signal: controller.signal, cache: "no-store",
      headers: {
        Accept: "application/json",
        ...(method !== "GET" && { "x-meeting-copilot-verification": "1" }),
        ...(data && !(data instanceof FormData) && { "Content-Type": "application/json" }),
      },
      body: data instanceof FormData ? data : data ? JSON.stringify(data) : undefined,
    }).catch(() => null);
    if (!response) throw new Error("本机模型服务未响应，请刷新状态。");
    if (response.status === 404 && path === "catalog") return null;
    const body = await response.json().catch(() => null);
    if (!response.ok || !body) {
      throw new Error(safeMessage(body?.detail?.message) || safeMessage(body?.detail) || "模型操作失败，请刷新状态。");
    }
    return body;
  } finally {
    window.clearTimeout(timer);
    signal.removeEventListener("abort", abort);
  }
}

export async function getModelCatalog(signal: AbortSignal): Promise<ModelCatalog | null> {
  const body = await request("catalog", signal);
  if (!body) return null;
  const model = Array.isArray(body.models) && body.models.find((row: ModelProgress) => row?.model_id === "xasr_960");
  if (!model || typeof body.models_dir !== "string") throw new Error("读取本机模型目录失败，请刷新状态。");
  return {
    models_dir: body.models_dir, models_dir_locked: body.models_dir_locked === true,
    active_engine: parseEngine(body.active_engine), selected_engine: parseEngine(body.selected_engine),
    model: {
      ...progress(model), sources: manualLinks(model.sources), version: typeof model.version === "string" ? model.version : "",
      used_bytes: number(model.used_bytes), download_bytes: number(model.download_bytes),
      installed_bytes: number(model.installed_bytes),
    },
  };
}

export async function getModelProgress(signal: AbortSignal) {
  return progress(await request("download/xasr_960", signal));
}

export type ModelAction = "download" | "cancel" | "activate" | "config" | "refresh" | "import";

export async function updateModel(action: ModelAction, signal: AbortSignal, value?: string | File) {
  if (action === "import") {
    if (!(value instanceof File) || !/\.(tar\.bz2|tar\.gz|zip)$/i.test(value.name)) {
      throw new Error("请选择 .tar.bz2、.tar.gz 或 .zip 格式的模型包。");
    }
    const data = new FormData();
    data.append("file", value, value.name);
    return request("import-archive", signal, "POST", data);
  }
  if (action === "download") {
    const source = value === "site_mirror" || value === "official_github" ? value : "auto";
    return request("download", signal, "POST", { model_id: "xasr_960", source });
  }
  if (action === "config") return request("config", signal, "PUT", { models_dir: typeof value === "string" ? value : "" });
  if (action === "cancel") return request("download/xasr_960/cancel", signal, "POST");
  if (action !== "refresh") return request(action, signal, "POST", { model_id: "xasr_960" });
}
