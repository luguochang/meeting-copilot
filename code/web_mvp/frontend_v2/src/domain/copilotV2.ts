import { parseDocumentSourceEvidence } from "../api/sourceEvidence";
import type { AskAiEvidence } from "./events";

export const copilotLabels = {
  deep_answer: "深度解答",
  concept_explain: "概念科普",
  catch_up: "错过速览",
  follow_up_questions: "追问建议",
  suggested_reply: "组织回应",
  knowledge_hit: "资料速递",
  action_risk: "风险待办",
} as const;

type CopilotKind = keyof typeof copilotLabels;

export interface CopilotCard {
  id: string;
  jobId: string;
  kind: CopilotKind;
  timeRangeMs?: { startMs: number | null; endMs: number | null };
  userRequest?: string;
  headline: string;
  body: string;
  speakableLine: string;
  groundingMode: "reference" | "grounded";
  evidence: AskAiEvidence[];
}

export interface CopilotRun {
  manual: boolean;
  status: "listening" | "looking_up_knowledge" | "delivered" | "quiet" | "error";
  jobId: string;
  quietReason: string;
  error: string;
  latencyMs: number | null;
  toolCalls: number | null;
  tokens: number | null;
}

export interface CopilotState {
  enabled: boolean;
  automatic: boolean;
  streamingCards?: CopilotCard[];
  interruptedJobs?: string[];
  latest: CopilotRun | null;
  cards: CopilotCard[];
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function text(value: unknown) {
  return typeof value === "string" ? value.trim() : "";
}

function count(value: unknown) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

function parseEvidence(value: unknown): AskAiEvidence[] {
  if (!Array.isArray(value)) return [];
  const bySource = new Map<string, AskAiEvidence>();
  for (const raw of value) {
    const item = record(raw);
    if (item.source_type === "document" || item.source_type === "project_state" || item.source_type === "meeting_attachment") {
      try {
        const source = parseDocumentSourceEvidence(item);
        bySource.set(source.sourceId, source);
      } catch {
        // A bad citation must not discard other sources, the card or the meeting snapshot.
      }
    } else if (!item.source_type || item.source_type === "transcript") {
      const segmentId = text(item.segment_id);
      const quote = text(item.quote);
      if (segmentId && quote) bySource.set(`transcript:${segmentId}`, {
        sourceType: "transcript", segmentId, quote, transcriptSeq: count(item.transcript_seq) ?? 0,
        startMs: count(item.start_ms), endMs: count(item.end_ms),
      });
    }
  }
  return [...bySource.values()];
}

function isKind(kind: unknown): kind is CopilotKind {
  return typeof kind === "string" && Object.hasOwn(copilotLabels, kind);
}

function metadata(item: Record<string, unknown>) {
  const time = record(item.time_range_ms);
  return {
    // Some providers insert a literal line break tag before refs. R1 caps
    // headlines at 16 characters, so even the suffix can arrive incomplete.
    headline: text(item.headline).split(/<br\s*\/?>/i, 1)[0].trim(),
    userRequest: text(item.user_request) || undefined,
    timeRangeMs: item.time_range_ms
      ? { startMs: count(time.start_ms), endMs: count(time.end_ms) } : undefined,
  };
}

export function parseCopilotDelta(raw: unknown, meetingId: string): CopilotCard | null {
  const frame = record(raw);
  if (frame.meeting_id !== meetingId || frame.type !== "copilot_v2.delta") return null;
  const item = record(frame.payload);
  const jobId = text(item.job_id);
  if (!jobId || !isKind(item.kind) || typeof item.delta !== "string" || !item.delta) return null;
  return {
    ...metadata(item), id: `draft:${jobId}`, jobId, kind: item.kind, body: item.delta,
    evidence: [], speakableLine: "", groundingMode: "reference",
  };
}

function parseCard(value: unknown): CopilotCard | null {
  const item = record(value);
  const { kind } = item;
  if (!isKind(kind)) return null;
  const id = text(item.id);
  const speakableLine = text(item.speakable_line);
  const body = text(item.body) || speakableLine || text(item.headline);
  if (!id || !body) return null;
  const evidence = parseEvidence(item.evidence);
  return {
    ...metadata(item), id, jobId: text(item.job_id), kind, body, speakableLine, evidence,
    groundingMode: evidence.length && item.grounding_mode === "grounded" ? "grounded" : "reference",
  };
}

function parseRun(item: Record<string, unknown>): CopilotRun | null {
  const { status } = item;
  if (status !== "listening" && status !== "looking_up_knowledge" && status !== "delivered"
    && status !== "quiet" && status !== "error") return null;
  return {
    status, jobId: text(item.job_id), quietReason: text(item.quiet_reason), manual: item.trigger_type === "user_request",
    error: ["AI 尚未配置", "AI 连接异常", "AI 响应超时", "副驾已关闭或 AI 配置不可用"].includes(text(item.error)) ? text(item.error) : "",
    latencyMs: count(item.latency_ms), toolCalls: count(item.tool_calls), tokens: count(item.tokens),
  };
}

export function parseCopilotSnapshot(value: unknown): CopilotState | undefined {
  const item = record(value);
  const cards = Array.isArray(item.cards) ? item.cards.map(parseCard).filter((card) => card !== null) : [];
  const enabled = item.enabled === true;
  if (!enabled && !cards.length) return undefined;
  return { enabled, automatic: enabled && item.automatic !== false, latest: parseRun(record(item.latest)), cards };
}

export function applyCopilotStatus(current: CopilotState, payload: Record<string, unknown>): CopilotState {
  const latest = parseRun(payload);
  if (!latest) return current;
  const card = latest.status === "delivered" ? parseCard(payload.card) : null;
  const cards = card ? [card, ...current.cards.filter((entry) =>
    entry.id !== card.id && (!card.jobId || entry.jobId !== card.jobId))] : current.cards;
  return reconcileCopilot(current, { ...current, latest, cards }, false)!;
}

function completed(next: CopilotState, jobId: string) {
  return (next.latest?.jobId === jobId && ["delivered", "quiet", "error"].includes(next.latest.status))
    || next.cards.some((card) => card.jobId === jobId);
}

// Periodic snapshots contain terminal jobs only. Preserve each in-flight stream
// across a refresh, but never resurrect it after completion or revocation.
export function reconcileCopilot(current: CopilotState | undefined, next: CopilotState | undefined, ended: boolean) {
  if (!next) return undefined;
  if (ended || !next.enabled) return { ...next, enabled: false, automatic: false,
    streamingCards: undefined, interruptedJobs: undefined };
  return {
    ...next,
    streamingCards: current?.streamingCards?.filter((card) => !completed(next, card.jobId)),
    interruptedJobs: current?.interruptedJobs?.filter((job) => !completed(next, job)),
  };
}

export function appendCopilotDelta(state: CopilotState, chunk: CopilotCard): CopilotState {
  if (!state.enabled || completed(state, chunk.jobId) || state.interruptedJobs?.includes(chunk.jobId)) return state;
  const streams = state.streamingCards ?? [];
  const found = streams.some((card) => card.jobId === chunk.jobId);
  const streamingCards = found
    ? streams.map((card) => card.jobId === chunk.jobId ? { ...card, body: card.body + chunk.body } : card)
    : [chunk, ...streams];
  return { ...state, streamingCards };
}

export function interruptCopilot(state?: CopilotState) {
  if (!state?.streamingCards?.length) return state;
  // The server cannot replay ephemeral chunks. Wait for the complete card
  // rather than splicing unrelated text across a gap in the SSE connection.
  const interruptedJobs = [...(state.interruptedJobs ?? []), ...state.streamingCards.map((card) => card.jobId)];
  return { ...state, streamingCards: [], interruptedJobs: interruptedJobs.slice(-8) };
}
