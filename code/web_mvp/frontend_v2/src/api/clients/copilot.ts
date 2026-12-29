import { coachUiRenderReceiptWire, parseCoachUiRenderReceipt } from "../../domain/coachUiRenderReceipt";
import { type CoachUiRenderReceipt, type SuggestionFeedback } from "../../domain/events";
import { coachRequestOutcomeFromSnapshot, type CoachRequestOutcome } from "../coachRequestOutcome";
import { ContractError } from "../schema";
import { type ContributionRequestOptions, type DiscussionWorkItem } from "./contracts";
import { apiRecord, type HttpTransport } from "./http";

export async function getDiscussion(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<DiscussionWorkItem | null> {
  const body = apiRecord(await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/work-items?kind=discussion&limit=20`, { signal }), "议题工作状态");
  if (!Array.isArray(body.items)) throw new ContractError("议题列表格式错误");
  const found = body.items.find((value) => value && typeof value === "object" && ["investigating", "waiting_for_evidence", "ready"].includes((value as { state?: string }).state ?? ""));
  if (!found) return null;
  const x = apiRecord(found, "当前议题");
  const id = typeof x.work_item_id === "string" ? x.work_item_id : x.id;
  if (typeof id !== "string" || typeof x.title !== "string" || typeof x.version !== "number") throw new ContractError("当前议题格式错误");
  return { ...(x as unknown as DiscussionWorkItem), id, context: x.context && typeof x.context === "object" ? x.context as Record<string, unknown> : {} };
}

export async function updateDiscussion(http: HttpTransport, meetingId: string, item: DiscussionWorkItem, changes: { title?: string; context?: Record<string, unknown>; state?: string }): Promise<DiscussionWorkItem> {
  const body = apiRecord(await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/work-items/${encodeURIComponent(item.id)}`, { method: "PATCH", body: JSON.stringify({ ...changes, expected_version: item.version }) }), "议题更新");
  const x = apiRecord(body.work_item, "当前议题");
  const id = typeof x.work_item_id === "string" ? x.work_item_id : x.id;
  if (typeof id !== "string" || typeof x.version !== "number") throw new ContractError("议题更新未返回版本");
  return { ...(x as unknown as DiscussionWorkItem), id };
}

export async function saveSuggestionFeedback(
  http: HttpTransport,
  meetingId: string,
  suggestionId: string,
  feedback: SuggestionFeedback,
  signal?: AbortSignal,
): Promise<void> {
  await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/suggestions/${encodeURIComponent(suggestionId)}/feedback`,
    {
      method: "PUT",
      body: JSON.stringify({ feedback }),
      signal,
    },
  );
}

export async function requestCopilot(http: HttpTransport, meetingId: string, request: string, idempotencyKey: string, signal?: AbortSignal) {
  const response = await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/coach/requests`, {
    method: "POST",
    headers: { "Idempotency-Key": idempotencyKey },
    body: JSON.stringify({ request }),
    signal,
  });
  const jobId = (response as { job?: { id?: string } })?.job?.id;
  if (typeof jobId !== "string" || !jobId) throw new Error("副驾任务编号缺失");
  return jobId;
}

export async function setCopilotAutomatic(http: HttpTransport, meetingId: string, automatic: boolean, signal?: AbortSignal) {
  const response = await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/coach/automatic`, {
    method: "PATCH",
    body: JSON.stringify({ automatic }),
    signal,
  });
  const enabled = (response as { automatic?: boolean })?.automatic;
  if (typeof enabled !== "boolean") throw new Error("副驾自动建议状态缺失");
  return enabled;
}

export async function requestRealtimeCoach(
  http: HttpTransport,
  meetingId: string,
  request: string,
  answerId: string | null = null,
  signal?: AbortSignal,
  options?: ContributionRequestOptions,
): Promise<string> {
  const idempotencyKey = typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const response = await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/coach/request`,
    {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ request, answer_id: answerId, ...(options ? {
        intent: options.intent,
        ...(options.topicId ? { topic_id: options.topicId } : {}),
        ...(options.expectedBasisRevision !== undefined ? { expected_basis_revision: options.expectedBasisRevision } : {}),
        ...(options.selectedSegmentIds?.length ? { selected_segment_ids: options.selectedSegmentIds } : {}),
      } : {}) }),
      signal,
    },
  );
  const jobId = (response as { job?: { id?: string } }).job?.id;
  if (!jobId) throw new Error("请求已提交，但未返回任务编号，请刷新会议查看结果");
  return jobId;
}

export async function getCoachRequestOutcome(http: HttpTransport, meetingId: string, jobId: string, signal?: AbortSignal): Promise<CoachRequestOutcome> {
  const snapshot = await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/snapshot`, { signal });
  return coachRequestOutcomeFromSnapshot(meetingId, jobId, snapshot);
}

export async function getCoachRequestStatus(http: HttpTransport, meetingId: string, jobId: string, signal?: AbortSignal): Promise<"pending" | "succeeded" | "failed" | "timed_out" | "no_change"> {
  const snapshot = await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/snapshot`, { signal }) as {
    jobs?: Array<{ id: string; status: string }>;
    coach_history?: Array<{ job_id?: string; status?: string }>;
    coach_decision?: { job_id?: string; status?: string };
    diagnostics?: { coach_runtime_history?: Array<{ job_id?: string; status?: string; outcome?: string }> };
  };
  const decision = snapshot.coach_decision?.job_id === jobId ? snapshot.coach_decision : null;
  if (decision?.status === "timed_out") return "timed_out";
  if (decision?.status === "failed") return "failed";
  if (snapshot.coach_history?.some((item) => item.job_id === jobId && item.status === "intervention")) return "succeeded";
  const result = snapshot.diagnostics?.coach_runtime_history?.find((item) => item.job_id === jobId);
  if (result?.status === "timed_out") return "timed_out";
  if (result?.outcome === "failure" || result?.status === "failed") return "failed";
  const job = snapshot.jobs?.find((item) => item.id === jobId);
  if (!job) return "failed";
  if (job?.status === "succeeded") return "no_change";
  if (["failed", "cancelled"].includes(job?.status ?? "")) return "failed";
  return "pending";
}

export async function markCoachUiRendered(http: HttpTransport, receipt: CoachUiRenderReceipt, signal?: AbortSignal): Promise<void> {
  const body = coachUiRenderReceiptWire(receipt);
  if (!parseCoachUiRenderReceipt(body)) throw new ContractError("建议渲染回执身份无效");
  await http.request(`/v2/traces/${encodeURIComponent(receipt.jobId)}/ui-rendered`, {
    method: "POST", body: JSON.stringify(body), signal,
  });
}

export async function markUiRendered(
  http: HttpTransport,
  jobId: string,
  eventSeq: number,
  draftSeq: number,
  signal?: AbortSignal,
): Promise<void> {
  await http.request(`/v2/traces/${encodeURIComponent(jobId)}/ui-rendered`, {
    method: "POST",
    body: JSON.stringify({
      event_seq: Math.max(0, Math.trunc(eventSeq)),
      draft_seq: Math.max(0, Math.trunc(draftSeq)),
    }),
    signal,
  });
}
