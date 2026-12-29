import {
  type MeetingFactKind,
  type MeetingFactStatus,
  type ReviewDocument,
  type ReviewDocumentKind,
  type ReviewDocumentRevision,
  type ReviewJobKind,
} from "../../domain/events";
import { ContractError, parseReviewDocument, parseReviewDocumentRevisions } from "../schema";
import { type CorrectionRetryReceipt, type MeetingExportFormat } from "./contracts";
import { ApiError, apiRecord, endpoint, errorMessage, responseBody, type HttpTransport } from "./http";

export async function exportMeeting(
  http: HttpTransport,
  meetingId: string,
  format: MeetingExportFormat,
  signal?: AbortSignal,
): Promise<void> {
  const query = new URLSearchParams({ format });
  const response = await fetch(
    endpoint(http.baseUrl, `/v2/meetings/${encodeURIComponent(meetingId)}/export?${query}`),
    {
      headers: {
        Accept: format === "json"
          ? "application/json"
          : format === "docx"
            ? "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            : "text/markdown",
      },
      signal,
    },
  );
  if (!response.ok) {
    const body = await responseBody(response);
    throw new ApiError(response.status, errorMessage(response.status, body), body);
  }
  const fallback = `${meetingId}.meeting.${format === "markdown" ? "md" : format}`;
  const disposition = response.headers.get("content-disposition") ?? "";
  const filename = disposition.match(/filename="([^"]+)"/)?.[1] ?? fallback;
  const objectUrl = URL.createObjectURL(await response.blob());
  try {
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

export async function exportDiagnosticBundle(http: HttpTransport, signal?: AbortSignal): Promise<void> {
  const response = await fetch(endpoint(http.baseUrl, "/v2/diagnostics/bundle"), {
    headers: { Accept: "application/zip" },
    signal,
  });
  if (!response.ok) {
    const body = await responseBody(response);
    throw new ApiError(response.status, errorMessage(response.status, body), body);
  }
  const disposition = response.headers.get("content-disposition") ?? "";
  const filename = disposition.match(/filename="([^"]+)"/)?.[1]
    ?? "meeting-copilot-diagnostics.zip";
  const objectUrl = URL.createObjectURL(await response.blob());
  try {
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

export async function saveReviewDocument(
  http: HttpTransport,
  meetingId: string,
  kind: ReviewDocumentKind,
  expectedRevision: number,
  contentJson: unknown,
  signal?: AbortSignal,
): Promise<ReviewDocument> {
  const body = await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/documents/${encodeURIComponent(kind)}`,
    {
      method: "PATCH",
      body: JSON.stringify({
        expected_revision: Math.max(0, Math.trunc(expectedRevision)),
        content_json: contentJson,
        version_source: "user_final",
      }),
      signal,
    },
  );
  const source = body && typeof body === "object" && "document" in body
    ? (body as { document: unknown }).document
    : body;
  return parseReviewDocument(source, kind, meetingId);
}

export async function getDocumentRevisions(
  http: HttpTransport,
  meetingId: string,
  kind: ReviewDocumentKind,
  signal?: AbortSignal,
): Promise<ReviewDocumentRevision[]> {
  const body = await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/documents/${encodeURIComponent(kind)}/revisions`,
    { signal },
  );
  return parseReviewDocumentRevisions(body);
}

export async function regenerateDocument(http: HttpTransport, meetingId: string, kind: ReviewDocumentKind, signal?: AbortSignal, expectedJobId?: string | null): Promise<void> {
  await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/documents/${encodeURIComponent(kind)}/regenerate`,
    { method: "POST", body: JSON.stringify({ preserve_user_final: true, expected_job_id: expectedJobId }), signal },
  );
}

export async function retryReviewJob(http: HttpTransport, meetingId: string, kind: ReviewJobKind, signal?: AbortSignal, expectedJobId?: string | null): Promise<void> {
  await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/jobs/${encodeURIComponent(kind)}/retry`,
    { method: "POST", body: JSON.stringify({ use_current_transcript_revision: true, expected_job_id: expectedJobId }), signal },
  );
}

export async function retryTranscriptCorrection(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<CorrectionRetryReceipt> {
  const result = apiRecord(await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/transcript/correction/retry`,
    { method: "POST", body: JSON.stringify({}), signal },
  ), "correction retry");
  const reason = result.reason;
  const segmentCount = result.segment_count;
  if ((reason !== "queued" && reason !== "in_flight" && reason !== "no_retryable_segments")
    || typeof segmentCount !== "number" || !Number.isSafeInteger(segmentCount) || segmentCount < 0) {
    throw new ContractError("校对服务尚未返回有效的任务状态，请刷新会议。");
  }
  return { reason, segmentCount };
}

export async function saveFactStatus(
  http: HttpTransport,
  meetingId: string,
  factType: MeetingFactKind,
  factId: string,
  status: MeetingFactStatus,
  signal?: AbortSignal,
): Promise<void> {
  if (!(["decision", "action_item", "risk", "open_question"] as MeetingFactKind[]).includes(factType)) {
    throw new ContractError("unsupported meeting fact type");
  }
  await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/entities/${encodeURIComponent(factId)}`,
    {
      method: "PATCH",
      body: JSON.stringify({ status }),
      signal,
    },
  );
}

export async function updateFact(
  http: HttpTransport,
  meetingId: string,
  factId: string,
  changes: { text: string; owner?: string | null; deadline?: string | null; mitigation?: string | null },
  expectedVersion: number,
  signal?: AbortSignal,
): Promise<void> {
  await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/entities/${encodeURIComponent(factId)}`,
    {
      method: "PATCH",
      body: JSON.stringify({ ...changes, expected_version: expectedVersion }),
      signal,
    },
  );
}

export async function mergeFacts(
  http: HttpTransport,
  meetingId: string,
  targetFactId: string,
  sourceFactId: string,
  expectedTargetVersion: number,
  expectedSourceVersion: number,
  signal?: AbortSignal,
): Promise<void> {
  await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/entities/${encodeURIComponent(targetFactId)}/merge`,
    {
      method: "POST",
      body: JSON.stringify({
        source_entity_id: sourceFactId,
        expected_target_version: expectedTargetVersion,
        expected_source_version: expectedSourceVersion,
      }),
      signal,
    },
  );
}
