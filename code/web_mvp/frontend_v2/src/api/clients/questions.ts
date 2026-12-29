import { type AskAiMessage, type AskAiScope, type AskAiThread, type DocumentSourceEvidence } from "../../domain/events";
import { ContractError } from "../schema";
import { isTranscriptEvidence, parseDocumentSourceEvidence, serializeDocumentSource } from "../sourceEvidence";
import { ApiError, apiRecord, apiString, endpoint, errorMessage, responseBody, type HttpTransport } from "./http";

function parseAskEvidence(value: unknown): AskAiMessage["evidence"] {
  if (!Array.isArray(value)) return [];
  return value.flatMap<AskAiMessage["evidence"][number]>((raw) => {
    const item = apiRecord(raw, "Ask AI evidence");
    if (item.source_type === "document" || item.source_type === "project_state" || item.source_type === "meeting_attachment") return [parseDocumentSourceEvidence(item)];
    const segmentId = typeof item.segment_id === "string" ? item.segment_id : "";
    if (!segmentId) return [];
    return [{
      sourceType: "transcript" as const,
      ...(typeof item.revision === "number" ? { revision: item.revision } : {}),
      ...(typeof item.evidence_hash === "string" ? { evidenceHash: item.evidence_hash } : {}),
      segmentId,
      transcriptSeq: typeof item.transcript_seq === "number" ? item.transcript_seq : 0,
      startMs: typeof item.start_ms === "number" ? item.start_ms : null,
      endMs: typeof item.end_ms === "number" ? item.end_ms : null,
      quote: typeof item.quote === "string" ? item.quote : "",
    }];
  });
}

function parseAskMessage(value: unknown): AskAiMessage {
  const item = apiRecord(value, "Ask AI message");
  const role = item.role === "assistant" ? "assistant" : "user";
  const scope = ["selection", "recent", "chapter", "meeting", "project"].includes(String(item.scope))
    ? item.scope as AskAiScope
    : "recent";
  const status = ["pending", "completed", "failed"].includes(String(item.status))
    ? item.status as AskAiMessage["status"]
    : "failed";
  const pinnedKind = ["note", "fact", "action_item"].includes(String(item.pinned_kind))
    ? item.pinned_kind as AskAiMessage["pinnedKind"]
    : null;
  return {
    messageId: apiString(item.message_id, "message_id"),
    threadId: apiString(item.thread_id, "thread_id"),
    meetingId: apiString(item.meeting_id, "meeting_id"),
    role,
    content: typeof item.content === "string" ? item.content : "",
    scope,
    evidence: parseAskEvidence(item.evidence),
    evidenceStatus: item.evidence_status === "valid" || item.evidence_status === "stale" ? item.evidence_status : "unknown",
    status,
    errorClass: typeof item.error_class === "string" ? item.error_class : null,
    pinnedKind,
    createdAtMs: typeof item.created_at_ms === "number" ? item.created_at_ms : 0,
    updatedAtMs: typeof item.updated_at_ms === "number" ? item.updated_at_ms : 0,
  };
}

async function readAskStream(
  response: Response, initialThreadId: string, onDelta: (text: string) => void,
): Promise<{ threadId: string; message: AskAiMessage }> {
  if (!response.ok) {
    const body = await responseBody(response);
    throw new ApiError(response.status, errorMessage(response.status, body), body);
  }
  if (!response.body) throw new ContractError("Ask AI stream is unavailable");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let threadId = initialThreadId;
  let completed: AskAiMessage | null = null;
  let streamError: Error | null = null;
  const consumeLine = (line: string) => {
    if (!line.trim()) return;
    const event = apiRecord(JSON.parse(line), "Ask AI event");
    if (event.type === "started") threadId = apiString(event.thread_id, "thread_id");
    if (event.type === "delta" && typeof event.text === "string") onDelta(event.text);
    if (event.type === "done") {
      threadId = apiString(event.thread_id, "thread_id");
      completed = parseAskMessage(event.message);
    }
    if (event.type === "error") {
      streamError = new Error(typeof event.error === "string" ? event.error : "AI 回答失败");
    }
  };
  for (;;) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";
    lines.forEach(consumeLine);
    if (done) break;
  }
  consumeLine(buffer);
  if (streamError) throw streamError;
  if (!completed || !threadId) throw new ContractError("Ask AI stream ended without a completed message");
  return { threadId, message: completed };
}

export async function getAskThreads(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<AskAiThread[]> {
  const body = apiRecord(await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/ask/threads`,
    { signal },
  ), "Ask AI threads response");
  if (!Array.isArray(body.threads)) throw new ContractError("threads must be an array");
  return body.threads.map((raw) => {
    const item = apiRecord(raw, "Ask AI thread");
    return {
      threadId: apiString(item.thread_id, "thread_id"),
      title: apiString(item.title, "thread title"),
      createdAtMs: typeof item.created_at_ms === "number" ? item.created_at_ms : 0,
      updatedAtMs: typeof item.updated_at_ms === "number" ? item.updated_at_ms : 0,
      messages: Array.isArray(item.messages) ? item.messages.map(parseAskMessage) : [],
    };
  });
}

export async function createMeetingEntity(
  http: HttpTransport,
  meetingId: string,
  input: {
    kind: "decision_candidate" | "action_item" | "risk" | "open_question";
    text: string;
    sourceMessageId?: string | null;
    evidence?: AskAiMessage["evidence"];
    sourceEvidence?: DocumentSourceEvidence[];
  },
  signal?: AbortSignal,
): Promise<void> {
  await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/entities`,
    {
      method: "POST",
      body: JSON.stringify({
        kind: input.kind,
        text: input.text,
        source_message_id: input.sourceMessageId || undefined,
        source_evidence: (input.sourceEvidence ?? []).map(serializeDocumentSource),
        evidence: (input.evidence ?? []).filter(isTranscriptEvidence).map((item) => ({
          segment_id: item.segmentId,
          transcript_seq: item.transcriptSeq,
          start_ms: item.startMs,
          end_ms: item.endMs,
          quote: item.quote,
        })),
      }),
      signal,
    },
  );
}

export async function askMeeting(
  http: HttpTransport,
  meetingId: string,
  input: {
    question: string;
    scope: AskAiScope;
    threadId?: string | null;
    segmentIds?: string[];
    chapterId?: string | null;
    recentMinutes?: 1 | 3 | 5 | 10;
    intent?: "catch_up";
    includeKnowledge?: boolean;
  },
  onDelta: (text: string) => void,
  signal?: AbortSignal,
): Promise<{ threadId: string; message: AskAiMessage }> {
  const response = await fetch(endpoint(
    http.baseUrl,
    `/v2/meetings/${encodeURIComponent(meetingId)}/ask/stream`,
  ), {
    method: "POST",
    headers: { Accept: "application/x-ndjson", "Content-Type": "application/json" },
    body: JSON.stringify({
      question: input.question,
      scope: input.scope,
      thread_id: input.threadId || undefined,
      segment_ids: input.segmentIds,
      chapter_id: input.chapterId || undefined,
      recent_minutes: input.recentMinutes,
      intent: input.intent,
      include_knowledge: input.includeKnowledge,
    }),
    signal,
  });
  return readAskStream(response, input.threadId ?? "", onDelta);
}

export async function pinAskMessage(
  http: HttpTransport,
  meetingId: string,
  messageId: string,
  pinnedKind: AskAiMessage["pinnedKind"],
  signal?: AbortSignal,
): Promise<AskAiMessage> {
  const body = apiRecord(await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/ask/messages/${encodeURIComponent(messageId)}`,
    { method: "PATCH", body: JSON.stringify({ pinned_kind: pinnedKind }), signal },
  ), "Ask AI message response");
  return parseAskMessage(body.message);
}
