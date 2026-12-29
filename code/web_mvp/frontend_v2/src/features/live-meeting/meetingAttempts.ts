import { ApiError, HttpMeetingApi, type MeetingApi } from "../../api/client";
import { parseImportJob } from "../../api/schema";

type Attempt = { id: string; started: number };
const pending = new Map<string, Attempt>();

const adapterIdentities = new WeakMap<MeetingApi, string>();

export function meetingStore(api: MeetingApi) {
  if (api instanceof HttpMeetingApi) return api.baseUrl;
  if (!adapterIdentities.has(api)) adapterIdentities.set(api, crypto.randomUUID());
  return adapterIdentities.get(api);
}

// An unacknowledged POST is not a failed transaction. Reuse its identity after remounts.
export function beginAttempt(parts: unknown[], create: () => string, recordedIds?: ReadonlySet<string>) {
  const key = "talktrace:pending:" + JSON.stringify(parts);
  let prior = pending.get(key);
  try {
    prior ??= JSON.parse(sessionStorage.getItem(key) ?? "null") as Attempt | undefined;
  } catch { /* session storage may be disabled */ }
  // A meeting which has already recorded audio is not an unconfirmed create.
  const replay = prior && typeof prior.id === "string" && !recordedIds?.has(prior.id)
    && Date.now() - prior.started < 30 * 60_000;
  const attempt = replay && prior ? prior : { id: create(), started: Date.now() };
  pending.set(key, attempt);
  try { sessionStorage.setItem(key, JSON.stringify(attempt)); } catch { /* retain in memory */ }
  return {
    id: attempt.id,
    replay: Boolean(replay),
    finish() {
      if (pending.get(key) !== attempt) return;
      pending.delete(key);
      try { sessionStorage.removeItem(key); } catch { /* storage unavailable */ }
    },
  };
}

export function definiteRejection(error: unknown) {
  return error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 408;
}

export async function importWithReceipt(api: MeetingApi, file: File, title?: string, defer = false) {
  if (!(api instanceof HttpMeetingApi)) {
    return defer ? api.importRecording(file, title, undefined, true) : api.importRecording(file, title);
  }
  const attempt = beginAttempt(
    ["upload", api.baseUrl, file.name, file.size, file.lastModified, title?.trim(), defer],
    () => crypto.randomUUID(),
  );
  const form = new FormData();
  form.append("file", file, file.name);
  if (defer) form.append("defer_transcription", "true");
  if (title?.trim()) form.append("title", title.trim());
  const response = await fetch(api.baseUrl + "/v2/meetings/import-audio", {
    method: "POST", headers: { Accept: "application/json", "Idempotency-Key": attempt.id }, body: form,
  });
  const body = await response.json();
  if (!response.ok) {
    const message = body?.detail?.message ?? body?.message ?? (typeof body?.detail === "string" ? body.detail : "录音导入失败");
    const error = new ApiError(response.status, message, body);
    if (definiteRejection(error)) attempt.finish();
    throw error;
  }
  const job = parseImportJob(body.import_job ?? body.job);
  const meetingId = body.meeting_id ?? body.meeting?.id ?? job?.meetingId ?? null;
  if (!meetingId && !job?.id) throw new Error("未收到导入结果，请重试同一文件");
  attempt.finish();
  return { meetingId, job };
}
