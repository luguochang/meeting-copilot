import {
  type MeetingNote,
  type MeetingNoteEvidence,
  type MeetingNoteSourceKind,
  type MeetingNoteStatus,
} from "../../domain/events";
import { ContractError } from "../schema";
import { parseDocumentSources } from "../sourceEvidence";
import { apiRecord, apiString, type HttpTransport } from "./http";

function parseNoteEvidence(value: unknown): MeetingNoteEvidence[] {
  if (!Array.isArray(value)) return [];
  return value.map((raw) => {
    const item = apiRecord(raw, "note evidence");
    return {
      ordinal: typeof item.ordinal === "number" ? item.ordinal : 0,
      meetingId: typeof item.meeting_id === "string" ? item.meeting_id : null,
      segmentId: apiString(item.segment_id, "note evidence segment_id"),
      transcriptSeq: typeof item.transcript_seq === "number" ? item.transcript_seq : null,
      startMs: typeof item.start_ms === "number" ? item.start_ms : null,
      endMs: typeof item.end_ms === "number" ? item.end_ms : null,
      quote: typeof item.quote === "string" ? item.quote : "",
    };
  });
}

function parseMeetingNote(value: unknown): MeetingNote {
  const item = apiRecord(value, "meeting note");
  const sourceKind = ["selection", "ask_ai", "manual"].includes(String(item.source_kind))
    ? item.source_kind as MeetingNoteSourceKind
    : "manual";
  const status = ["active", "archived", "deleted"].includes(String(item.status))
    ? item.status as MeetingNoteStatus
    : "active";
  return {
    noteId: apiString(item.note_id, "note_id"),
    ...(item.standalone === true ? { standalone: true } : {}),
    meetingId: typeof item.meeting_id === "string" ? item.meeting_id : null,
    title: apiString(item.title, "note title"),
    body: typeof item.body === "string" ? item.body : "",
    sourceKind,
    sourceMessageId: typeof item.source_message_id === "string" ? item.source_message_id : null,
    version: typeof item.version === "number" ? item.version : 1,
    status,
    createdAtMs: typeof item.created_at_ms === "number" ? item.created_at_ms : 0,
    updatedAtMs: typeof item.updated_at_ms === "number" ? item.updated_at_ms : 0,
    evidence: parseNoteEvidence(item.evidence),
    sourceEvidence: parseDocumentSources(item.source_evidence),
    evidenceStatus: item.evidence_status === "valid" || item.evidence_status === "stale" ? item.evidence_status : "unknown",
  };
}

function noteEvidencePayload(evidence: Array<Omit<MeetingNoteEvidence, "ordinal" | "meetingId"> & { meetingId?: string | null }>) {
  return evidence.map((item) => ({
    meeting_id: item.meetingId || undefined,
    segment_id: item.segmentId,
    transcript_seq: item.transcriptSeq,
    start_ms: item.startMs,
    end_ms: item.endMs,
    quote: item.quote,
  }));
}

export async function listNotes(
  http: HttpTransport,
  query: { meetingId?: string | null; status?: MeetingNoteStatus | "all"; query?: string; limit?: number } = {},
  signal?: AbortSignal,
): Promise<MeetingNote[]> {
  const params = new URLSearchParams();
  if (query.meetingId) params.set("meeting_id", query.meetingId);
  if (query.status) params.set("status", query.status);
  if (query.query?.trim()) params.set("query", query.query.trim());
  if (query.limit) params.set("limit", String(query.limit));
  const body = apiRecord(await http.request(`/v2/notes${params.size ? `?${params}` : ""}`, { signal }), "notes response");
  if (!Array.isArray(body.notes)) throw new ContractError("notes must be an array");
  return body.notes.map(parseMeetingNote);
}

export async function listNotesPage(http: HttpTransport, query: { meetingId?: string | null; status?: MeetingNoteStatus | "all"; query?: string; limit?: number; cursor?: string | null } = {}, signal?: AbortSignal) {
  const params = new URLSearchParams({ limit: String(query.limit ?? 50) });
  if (query.meetingId) params.set("meeting_id", query.meetingId);
  if (query.status) params.set("status", query.status);
  if (query.query?.trim()) params.set("query", query.query.trim());
  if (query.cursor) params.set("cursor", query.cursor);
  const body = apiRecord(await http.request(`/v2/notes/page?${params}`, { signal }), "notes page");
  if (!Array.isArray(body.items) || typeof body.has_more !== "boolean") throw new ContractError("笔记分页格式无效");
  return { items: body.items.map(parseMeetingNote), nextCursor: typeof body.next_cursor === "string" ? body.next_cursor : null, hasMore: body.has_more };
}

export async function getNote(http: HttpTransport, noteId: string, signal?: AbortSignal) { return parseMeetingNote(apiRecord(await http.request(`/v2/notes/${encodeURIComponent(noteId)}`, { signal }), "note").note); }

export async function createNote(
  http: HttpTransport,
  meetingId: string | null,
  input: {
    title?: string;
    body: string;
    sourceKind: MeetingNoteSourceKind;
    sourceMessageId?: string | null;
    evidence?: Array<Omit<MeetingNoteEvidence, "ordinal" | "meetingId"> & { meetingId?: string | null }>;
  },
  signal?: AbortSignal,
): Promise<MeetingNote> {
  const body = apiRecord(await http.request(
    meetingId === null ? "/v2/notes" : `/v2/meetings/${encodeURIComponent(meetingId)}/notes`,
    {
      method: "POST",
      body: JSON.stringify({
        title: input.title ?? "",
        body: input.body,
        source_kind: input.sourceKind,
        source_message_id: input.sourceMessageId || undefined,
        evidence: noteEvidencePayload(input.evidence ?? []),
      }),
      signal,
    },
  ), "create note response");
  return parseMeetingNote(body.note);
}

export async function updateNote(
  http: HttpTransport,
  noteId: string,
  expectedVersion: number,
  changes: { title?: string; body?: string; status?: MeetingNoteStatus },
  signal?: AbortSignal,
): Promise<MeetingNote> {
  const body = apiRecord(await http.request(
    `/v2/notes/${encodeURIComponent(noteId)}`,
    {
      method: "PATCH",
      body: JSON.stringify({ expected_version: expectedVersion, ...changes }),
      signal,
    },
  ), "update note response");
  return parseMeetingNote(body.note);
}

export async function deleteNote(http: HttpTransport, noteId: string, expectedVersion: number, signal?: AbortSignal): Promise<MeetingNote> {
  const params = new URLSearchParams({ expected_version: String(expectedVersion) });
  const body = apiRecord(await http.request(
    `/v2/notes/${encodeURIComponent(noteId)}?${params}`,
    { method: "DELETE", signal },
  ), "delete note response");
  return parseMeetingNote(body.note);
}

export async function addNoteEvidence(
  http: HttpTransport,
  noteId: string,
  evidence: Array<Omit<MeetingNoteEvidence, "ordinal" | "meetingId"> & { meetingId?: string | null }>,
  signal?: AbortSignal,
): Promise<MeetingNote> {
  const body = apiRecord(await http.request(
    `/v2/notes/${encodeURIComponent(noteId)}/evidence`,
    { method: "POST", body: JSON.stringify({ evidence: noteEvidencePayload(evidence) }), signal },
  ), "add note evidence response");
  return parseMeetingNote(body.note);
}

export async function deleteNoteEvidence(http: HttpTransport, noteId: string, ordinal: number, signal?: AbortSignal): Promise<MeetingNote> {
  const body = apiRecord(await http.request(
    `/v2/notes/${encodeURIComponent(noteId)}/evidence/${ordinal}`,
    { method: "DELETE", signal },
  ), "delete note evidence response");
  return parseMeetingNote(body.note);
}
