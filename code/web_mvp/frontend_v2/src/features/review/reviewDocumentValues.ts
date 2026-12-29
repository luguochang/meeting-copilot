import type { TranscriptSegment } from "../../domain/events";

export function displayText(segment: TranscriptSegment): string {
  return segment.normalizedText.trim() || segment.text.trim();
}

export interface EditableDecision {
  id: string;
  text: string;
  status: string;
  evidenceSegmentId: string | null;
}

export interface EditableActionItem extends EditableDecision {
  owner: string | null;
  deadline: string | null;
}

export interface EditableRisk extends EditableDecision {
  mitigation: string | null;
}

export interface EditableTranscriptSegment {
  segmentId: string;
  text: string;
  startedAtMs: number | null;
  endedAtMs: number | null;
  speakerId: string | null;
  speakerLabel: string | null;
  speakerConfidence: number | null;
}

function contentItems(content: unknown, key: string): unknown[] | null {
  if (Array.isArray(content)) return content;
  if (!content || typeof content !== "object") return null;
  const source = content as Record<string, unknown>;
  const value = source[key] ?? source.items ?? source.segments;
  return Array.isArray(value) ? value : null;
}

export function editableDecisions(content: unknown, fallback: EditableDecision[]): EditableDecision[] {
  const values = contentItems(content, "decisions");
  if (!values) return fallback;
  return values.flatMap((value, index) => {
    if (typeof value === "string" && value.trim()) {
      return [{ id: `decision-user-${index}`, text: value.trim(), status: "confirmed", evidenceSegmentId: null }];
    }
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    const item = value as Record<string, unknown>;
    const text = typeof item.text === "string" ? item.text.trim() : "";
    if (!text) return [];
    return [{
      id: typeof item.id === "string" ? item.id : `decision-user-${index}`,
      text,
      status: typeof item.status === "string" ? item.status : "confirmed",
      evidenceSegmentId: typeof item.evidence_segment_id === "string"
        ? item.evidence_segment_id
        : typeof item.evidenceSegmentId === "string" ? item.evidenceSegmentId : null,
    }];
  });
}

export function decisionConfirmationLabel(status: string): string {
  if (status === "confirmed") return "已确认";
  if (status === "candidate") return "待确认";
  if (status === "dismissed") return "已放弃";
  return "状态待核对";
}

export function editableActions(content: unknown, fallback: EditableActionItem[]): EditableActionItem[] {
  const values = contentItems(content, "action_items");
  if (!values) return fallback;
  return values.flatMap((value, index) => {
    if (typeof value === "string" && value.trim()) {
      return [{ id: `action-user-${index}`, text: value.trim(), status: "open", evidenceSegmentId: null, owner: null, deadline: null }];
    }
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    const item = value as Record<string, unknown>;
    const text = typeof item.text === "string" ? item.text.trim() : typeof item.item === "string" ? item.item.trim() : "";
    if (!text) return [];
    return [{
      id: typeof item.id === "string" ? item.id : `action-user-${index}`,
      text,
      status: typeof item.status === "string" ? item.status : "open",
      evidenceSegmentId: typeof item.evidence_segment_id === "string"
        ? item.evidence_segment_id
        : typeof item.evidenceSegmentId === "string" ? item.evidenceSegmentId : null,
      owner: typeof item.owner === "string" && item.owner.trim() ? item.owner.trim() : null,
      deadline: typeof item.deadline === "string" && item.deadline.trim() ? item.deadline.trim() : null,
    }];
  });
}

export function editableRisks(content: unknown, fallback: EditableRisk[]): EditableRisk[] {
  const values = contentItems(content, "risks");
  if (!values) return fallback;
  return values.flatMap((value, index) => {
    if (typeof value === "string" && value.trim()) {
      return [{ id: `risk-user-${index}`, text: value.trim(), status: "open", evidenceSegmentId: null, mitigation: null }];
    }
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    const item = value as Record<string, unknown>;
    const text = typeof item.text === "string" ? item.text.trim() : "";
    if (!text) return [];
    return [{
      id: typeof item.id === "string" ? item.id : `risk-user-${index}`,
      text,
      status: typeof item.status === "string" ? item.status : "open",
      evidenceSegmentId: typeof item.evidence_segment_id === "string"
        ? item.evidence_segment_id
        : typeof item.evidenceSegmentId === "string" ? item.evidenceSegmentId : null,
      mitigation: typeof item.mitigation === "string" && item.mitigation.trim() ? item.mitigation.trim() : null,
    }];
  });
}

export function editableTranscript(content: unknown, fallback: EditableTranscriptSegment[]): EditableTranscriptSegment[] {
  const values = contentItems(content, "transcript");
  if (!values) return fallback;
  return values.flatMap((value, index) => {
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    const item = value as Record<string, unknown>;
    const text = typeof item.text === "string" ? item.text : "";
    const segmentId = typeof item.segment_id === "string"
      ? item.segment_id
      : typeof item.segmentId === "string" ? item.segmentId : `segment-user-${index}`;
    const fallbackSegment = fallback.find((segment) => segment.segmentId === segmentId);
    return [{
      segmentId,
      text,
      startedAtMs: typeof item.started_at_ms === "number" ? item.started_at_ms : typeof item.startedAtMs === "number" ? item.startedAtMs : null,
      endedAtMs: typeof item.ended_at_ms === "number" ? item.ended_at_ms : typeof item.endedAtMs === "number" ? item.endedAtMs : null,
      speakerId: typeof item.speaker_id === "string"
        ? item.speaker_id
        : typeof item.speakerId === "string" ? item.speakerId : fallbackSegment?.speakerId ?? null,
      speakerLabel: typeof item.speaker_label === "string"
        ? item.speaker_label
        : typeof item.speakerLabel === "string" ? item.speakerLabel : fallbackSegment?.speakerLabel ?? null,
      speakerConfidence: typeof item.speaker_confidence === "number"
        ? item.speaker_confidence
        : typeof item.speakerConfidence === "number" ? item.speakerConfidence : fallbackSegment?.speakerConfidence ?? null,
    }];
  });
}

export const decisionsContent = (items: EditableDecision[]) => ({ decisions: items });
export const actionsContent = (items: EditableActionItem[]) => ({ action_items: items });
export const risksContent = (items: EditableRisk[]) => ({ risks: items });
export const transcriptContent = (items: EditableTranscriptSegment[]) => ({
  segments: items.map((item) => ({
    segment_id: item.segmentId,
    text: item.text,
    started_at_ms: item.startedAtMs,
    ended_at_ms: item.endedAtMs,
    speaker_id: item.speakerId,
    speaker_label: item.speakerLabel,
    speaker_confidence: item.speakerConfidence,
  })),
});
