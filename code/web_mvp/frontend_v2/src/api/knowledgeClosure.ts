import { ApiError } from "./client";
import { resolveLocalApiBase } from "./localApiBase";

export interface ArchiveRequest {
  project_id: string;
  document_kind?: "minutes" | "decisions" | "action_items" | "risks" | "transcript";
  accept_ai_draft_as_final?: boolean;
  confirm_available?: boolean;
  trigger_summary?: boolean;
  trigger_reconcile?: boolean;
}

interface Summary {
  summary_text: string;
  key_terms: string[];
  summary_source: "extractive" | "llm";
  document_id: string;
  version_id: string;
}

export interface ArchiveResult {
  project_id: string;
  meeting_id: string;
  document_id: string;
  version_id: string;
  user_version: number;
  confirmed: boolean;
  summary: Summary & { project_id: string; updated_at_ms: number; content_hash: string };
  reconcile_job_id: string | null;
  already_archived: boolean;
}

export interface ProjectMeeting {
  meeting_id: string;
  title: string;
  status: string;
  created_at_ms: number;
  transcript_segment_count: number;
  has_minutes: boolean;
  has_user_final: boolean;
  open_action_count: number;
  archived_document_id: string | null;
  archived_at_ms: number | null;
}

export interface ProjectMeetingsPage {
  items: ProjectMeeting[];
  next_cursor: string | null;
  has_more: boolean;
}

interface Outcome {
  id: string;
  text: string;
  owner: string | null;
  due: string | null;
  deadline: string | null;
  status: string;
  source_meeting_id: string | null;
  source_type: "review_document" | "project_state";
  confirmed_at_ms: number;
  version_id?: string;
  document_id?: string;
  revision?: number;
}

export interface ProjectBriefing {
  project: { id: string; name: string; description: string };
  latest_meeting: (Omit<ProjectMeeting, "open_action_count"> & { summary_text: string | null }) | null;
  meeting_count: number;
  confirmed_decisions: Outcome[];
  open_action_items: Outcome[];
  key_documents: (Summary & {
    id: string; title: string; source_meeting_id: string | null; version: number;
    source_status: string; confirmed_at_ms: number;
  })[];
  document_count: number;
  needs_review_count: number;
}

async function request(path: string, signal?: AbortSignal, payload?: ArchiveRequest) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) abort();
  signal?.addEventListener("abort", abort, { once: true });
  const timer = window.setTimeout(abort, payload ? 30_000 : 10_000);
  try {
    const base = resolveLocalApiBase(import.meta.env.VITE_API_BASE_URL ?? "");
    const response = await fetch(base + path, {
      method: payload ? "POST" : "GET",
      headers: { Accept: "application/json", ...(payload && { "Content-Type": "application/json" }) },
      signal: controller.signal,
      body: payload ? JSON.stringify(payload) : undefined,
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new ApiError(response.status, data?.detail?.message ?? "项目请求失败，请刷新重试。", data);
    if (!data || typeof data !== "object") throw new Error("项目数据不完整，请刷新重试。");
    return data;
  } catch (err) {
    if (controller.signal.aborted && !signal?.aborted) {
      throw new Error(payload ? "未收到归档回执，请核对项目资料或重新确认。" : "读取项目资料超时，请重试。");
    }
    if (err instanceof TypeError) throw new Error("无法连接本地工作台，请检查服务后重试。");
    throw err;
  } finally {
    window.clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
}

const projectPath = (id: string) => "/v2/knowledge/projects/" + encodeURIComponent(id);

export async function archiveMeetingToProject(meetingId: string, payload: ArchiveRequest, signal?: AbortSignal): Promise<ArchiveResult> {
  const data = await request("/v2/meetings/" + encodeURIComponent(meetingId) + "/archive-to-project", signal, payload);
  if (data.meeting_id !== meetingId || data.project_id !== payload.project_id || !data.document_id || !data.version_id
    || typeof data.confirmed !== "boolean" || typeof data.already_archived !== "boolean"
    || typeof data.summary?.summary_text !== "string") throw new Error("归档回执不完整，请核对项目资料。");
  return data;
}

interface PageQuery { cursor?: string | null; limit?: number; offset?: number; signal?: AbortSignal }

export async function listProjectMeetings(projectId: string, params: PageQuery = {}, signal?: AbortSignal): Promise<ProjectMeetingsPage> {
  const search = new URLSearchParams();
  if (params.limit != null) search.set("limit", String(params.limit));
  if (params.cursor) search.set("cursor", params.cursor);
  else if (params.offset != null) search.set("offset", String(params.offset));
  const data = await request(projectPath(projectId) + "/meetings" + (search.size ? "?" + search : ""), signal ?? params.signal);
  if (!Array.isArray(data.items) || data.items.some((item: ProjectMeeting) => !item?.meeting_id)
    || typeof data.has_more !== "boolean" || (data.has_more && !data.next_cursor)) {
    throw new Error("关联会议列表不完整，请刷新重试。");
  }
  return data;
}

export async function getProjectBriefing(projectId: string, signal?: AbortSignal): Promise<ProjectBriefing> {
  const data = await request(projectPath(projectId) + "/briefing", signal);
  if (data.project?.id !== projectId || !Array.isArray(data.key_documents) || !Array.isArray(data.open_action_items)
    || !Array.isArray(data.confirmed_decisions) || !Number.isInteger(data.needs_review_count)) {
    throw new Error("简报暂不可用，请重试。");
  }
  return data;
}
