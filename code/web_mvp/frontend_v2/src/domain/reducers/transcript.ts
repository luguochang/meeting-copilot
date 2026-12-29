import {
  type ActivePartial,
  type MeetingEvent,
  type MeetingSpeaker,
  type MeetingViewState,
  type TranscriptSegment,
} from "../events";
import { asRecord, numberValue, stringValue } from "./fields";

interface SpeakerAttribution {
  speakerId?: string | null;
  speakerLabel?: string | null;
}

function applySpeakerLabels<T extends SpeakerAttribution>(
  items: T[],
  speakers: MeetingSpeaker[],
): T[] {
  if (!items.length || !speakers.length) return items;
  const labels = new Map(speakers.map((speaker) => [speaker.speakerId, speaker.speakerLabel]));
  return items.map((item) => {
    const label = item.speakerId ? labels.get(item.speakerId) : null;
    return label && label !== item.speakerLabel ? { ...item, speakerLabel: label } : item;
  });
}

function mergeMeetingSpeakers(current: MeetingSpeaker[], incoming: MeetingSpeaker[]): MeetingSpeaker[] {
  const byId = new Map(current.map((speaker) => [speaker.speakerId, speaker]));
  for (const speaker of incoming) byId.set(speaker.speakerId, speaker);
  return [...byId.values()].sort((left, right) => left.ordinal - right.ordinal);
}

export function applySpeakers(state: MeetingViewState, speakers: MeetingSpeaker[]): MeetingViewState {
  const mergedSpeakers = mergeMeetingSpeakers(state.speakers, speakers);
  return {
    ...state,
    speakers: mergedSpeakers,
    segments: applySpeakerLabels(state.segments, mergedSpeakers),
    fullTranscript: applySpeakerLabels(state.fullTranscript, mergedSpeakers),
    semanticParagraphs: applySpeakerLabels(state.semanticParagraphs ?? [], mergedSpeakers),
    activeParagraph: state.activeParagraph
      ? applySpeakerLabels([state.activeParagraph], mergedSpeakers)[0]
      : null,
    speakerLoadState: "ready",
    speakerError: null,
  };
}

export function mergeTranscriptSegments(...collections: TranscriptSegment[][]): TranscriptSegment[] {
  const byId = new Map<string, TranscriptSegment>();
  for (const segments of collections) {
    for (const segment of segments) {
      const current = byId.get(segment.segmentId);
      if (!current) {
        byId.set(segment.segmentId, segment);
        continue;
      }
      const textWinner = segment.revision > current.revision ||
          (segment.revision === current.revision && segment.updatedAtMs > current.updatedAtMs)
        ? segment
        : current;
      const speakerWinner = selectSpeakerProjection(current, segment, textWinner);
      const correctionWinner = selectCorrectionProjection(current, segment, textWinner);
      byId.set(segment.segmentId, {
        ...textWinner,
        sourceTrack: textWinner.sourceTrack ?? current.sourceTrack ?? segment.sourceTrack,
        correctionStatus: correctionWinner.correctionStatus,
        correctionBeforeText: correctionWinner.correctionBeforeText,
        correctionAfterText: correctionWinner.correctionAfterText,
        correctionErrorClass: correctionWinner.correctionErrorClass,
        correctionUpdatedAtMs: correctionWinner.correctionUpdatedAtMs,
        speakerId: speakerWinner.speakerId,
        speakerLabel: speakerWinner.speakerLabel,
        speakerConfidence: speakerWinner.speakerConfidence,
        speakerAttributionRevision: speakerWinner.speakerAttributionRevision,
        speakerAttributionSource: speakerWinner.speakerAttributionSource,
        speakerAttributionReason: speakerWinner.speakerAttributionReason,
      });
    }
  }
  return [...byId.values()].sort((a, b) => a.transcriptSeq - b.transcriptSeq);
}

function selectCorrectionProjection(current: TranscriptSegment, incoming: TranscriptSegment, textWinner: TranscriptSegment) {
  if (current.revision !== incoming.revision || current.evidenceHash !== incoming.evidenceHash) return textWinner;
  // No-change completions and job transitions update their own clock without revising the transcript.
  const currentAt = current.correctionUpdatedAtMs ?? -1;
  const incomingAt = incoming.correctionUpdatedAtMs ?? -1;
  if (currentAt !== incomingAt) return incomingAt > currentAt ? incoming : current;
  // A verified result for the same evidence is final even if a pending page shares its millisecond.
  const verified = (segment: TranscriptSegment) => segment.correctionStatus === "no_change" || segment.correctionStatus === "changed";
  if (verified(current) !== verified(incoming)) return verified(incoming) ? incoming : current;
  return textWinner;
}

function selectSpeakerProjection(
  current: TranscriptSegment,
  incoming: TranscriptSegment,
  fallback: TranscriptSegment,
): TranscriptSegment {
  const currentRevision = current.speakerAttributionRevision ?? 0;
  const incomingRevision = incoming.speakerAttributionRevision ?? 0;
  if (incomingRevision > currentRevision) return incoming;
  if (currentRevision > incomingRevision) return current;
  if (incomingRevision > 0) return incoming.updatedAtMs > current.updatedAtMs ? incoming : current;
  if (incoming.speakerId && !current.speakerId) return incoming;
  if (current.speakerId && !incoming.speakerId) return current;
  return fallback;
}

export function compactSegments(segments: TranscriptSegment[]) {
  const ordered = [...segments].sort((a, b) => a.transcriptSeq - b.transcriptSeq);
  return {
    segments: ordered,
    archivedTranscript: "",
    archivedSegmentCount: 0,
  };
}

function eventSegment(event: MeetingEvent): TranscriptSegment | null {
  const wrapper = asRecord(event.payload.segment) ?? event.payload;
  const track = stringValue(wrapper, "source_track", "sourceTrack");
  const segmentId = stringValue(wrapper, "segment_id", "segmentId") ?? event.aggregateId;
  const text = stringValue(wrapper, "text");
  const normalizedText = stringValue(wrapper, "normalized_text", "normalizedText") ?? text;
  const transcriptSeq = numberValue(wrapper, "transcript_seq", "transcriptSeq");
  if (!segmentId || !text || !normalizedText || transcriptSeq === null) return null;
  return {
    meetingId: event.meetingId,
    segmentId,
    sourceTrack: track === "microphone" || track === "system_audio" || track === "uploaded_file" ? track : null,
    finalId: stringValue(wrapper, "final_id", "finalId") ?? segmentId,
    transcriptSeq,
    text,
    normalizedText,
    startedAtMs: numberValue(wrapper, "started_at_ms", "startedAtMs"),
    endedAtMs: numberValue(wrapper, "ended_at_ms", "endedAtMs"),
    revision: numberValue(wrapper, "revision") ?? 1,
    evidenceHash: stringValue(wrapper, "evidence_hash", "evidenceHash") ?? "",
    speakerId: stringValue(wrapper, "speaker_id", "speakerId"),
    speakerLabel: stringValue(wrapper, "speaker_label", "speakerLabel"),
    speakerConfidence: numberValue(wrapper, "speaker_confidence", "speakerConfidence"),
    speakerAttributionRevision: numberValue(
      wrapper,
      "speaker_attribution_revision",
      "speakerAttributionRevision",
    ) ?? 0,
    speakerAttributionSource: stringValue(
      wrapper,
      "speaker_attribution_source",
      "speakerAttributionSource",
    ),
    speakerAttributionReason: stringValue(
      wrapper,
      "speaker_attribution_reason",
      "speakerAttributionReason",
    ),
    correctionStatus: stringValue(wrapper, "correction_status", "correctionStatus") ?? "pending",
    correctionBeforeText: stringValue(wrapper, "correction_before_text", "correctionBeforeText"),
    correctionAfterText: stringValue(wrapper, "correction_after_text", "correctionAfterText"),
    correctionErrorClass: stringValue(wrapper, "correction_error_class", "correctionErrorClass"),
    correctionUpdatedAtMs: numberValue(wrapper, "correction_updated_at_ms", "correctionUpdatedAtMs"),
    createdAtMs: numberValue(wrapper, "created_at_ms", "createdAtMs") ?? event.occurredAtMs,
    updatedAtMs: numberValue(wrapper, "updated_at_ms", "updatedAtMs") ?? event.occurredAtMs,
  };
}

interface SpeakerRevisionProjection {
  segmentId: string;
  attributionRevision: number;
  speakerId: string | null;
  speakerLabel: string | null;
  speakerConfidence: number | null;
  source: string;
  reason: string;
}

function eventSpeakerRevision(event: MeetingEvent): SpeakerRevisionProjection | null {
  const payload = event.payload;
  const segmentId = stringValue(payload, "segment_id");
  const meetingId = stringValue(payload, "meeting_id");
  const attributionRevision = numberValue(payload, "attribution_revision");
  const runId = stringValue(payload, "run_id");
  const source = stringValue(payload, "source");
  const reason = stringValue(payload, "reason");
  const rawSpeakerId = payload.speaker_id;
  const rawSpeakerLabel = payload.speaker_label;
  const rawConfidence = payload.speaker_confidence;
  if (event.aggregateType !== "transcript_segment" || segmentId !== event.aggregateId ||
      meetingId !== event.meetingId || !runId || !source || !reason ||
      attributionRevision === null || !Number.isInteger(attributionRevision) || attributionRevision < 1 ||
      (rawSpeakerId !== null && (typeof rawSpeakerId !== "string" || !rawSpeakerId.trim())) ||
      (rawSpeakerLabel !== null && (typeof rawSpeakerLabel !== "string" || !rawSpeakerLabel.trim())) ||
      (rawConfidence !== null && (typeof rawConfidence !== "number" || !Number.isFinite(rawConfidence) ||
        rawConfidence < 0 || rawConfidence > 1))) {
    return null;
  }
  const speakerId = rawSpeakerId === null ? null : rawSpeakerId.trim();
  const speakerLabel = rawSpeakerLabel === null ? null : rawSpeakerLabel.trim();
  if ((speakerId === null && (speakerLabel !== null || rawConfidence !== null)) ||
      (speakerId !== null && speakerLabel === null)) return null;
  return {
    segmentId,
    attributionRevision,
    speakerId,
    speakerLabel,
    speakerConfidence: rawConfidence,
    source,
    reason,
  };
}

function applySpeakerRevision(
  segments: TranscriptSegment[],
  revision: SpeakerRevisionProjection,
): TranscriptSegment[] {
  return segments.map((segment) => {
    if (segment.segmentId !== revision.segmentId ||
        revision.attributionRevision <= (segment.speakerAttributionRevision ?? 0)) return segment;
    return {
      ...segment,
      speakerId: revision.speakerId,
      speakerLabel: revision.speakerLabel,
      speakerConfidence: revision.speakerConfidence,
      speakerAttributionRevision: revision.attributionRevision,
      speakerAttributionSource: revision.source,
      speakerAttributionReason: revision.reason,
    };
  });
}

function eventPartial(event: MeetingEvent): ActivePartial | null {
  const text = stringValue(event.payload, "text", "partial_text", "partialText");
  if (!text) return null;
  return {
    segmentId: stringValue(event.payload, "segment_id", "segmentId") ?? event.aggregateId,
    text,
    startedAtMs: numberValue(event.payload, "started_at_ms", "startedAtMs"),
    updatedAtMs: event.occurredAtMs,
  };
}

export function applySegment(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const segment = eventSegment(event);
  if (segment) {
    const segments = mergeTranscriptSegments(next.segments, [segment]);
    const fullTranscript = next.fullTranscript.length
      ? mergeTranscriptSegments(next.fullTranscript, [segment])
      : next.fullTranscript;
    return {
      ...next,
      ...compactSegments(segments),
      fullTranscript,
      activePartial: event.type === "transcript.segment.finalized" ? null : next.activePartial,
    };
  }
  return next;
}

export function applyRevision(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const revision = eventSpeakerRevision(event);
  if (revision) {
    return {
      ...next,
      segments: applySpeakerRevision(next.segments, revision),
      fullTranscript: applySpeakerRevision(next.fullTranscript, revision),
    };
  }
  return next;
}

export function applyPartial(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  return { ...next, activePartial: eventPartial(event) };
}
