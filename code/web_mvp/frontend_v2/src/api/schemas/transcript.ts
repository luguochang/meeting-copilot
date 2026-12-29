import {
  type ActivePartial,
  type LiveAnalysisProfile,
  type MeetingSpeaker,
  type SemanticParagraph,
  type TranscriptPage,
  type TranscriptSegment,
} from "../../domain/events";
import {
  ContractError,
  first,
  nonNegativeInteger,
  nullableConfidence,
  nullableString,
  optionalBoolean,
  optionalNumber,
  optionalRecord,
  optionalString,
  record,
  requiredNumber,
  requiredString,
  strings,
  type JsonRecord,
} from "./common";

function recoveryProvenance(value: unknown): TranscriptSegment["recoveryProvenance"] {
  if (value === undefined || value === null) return undefined;
  const x = record(value, "recovery_provenance");
  if ((x.track !== "microphone" && x.track !== "system_audio") || x.timing !== "whole_audio_range" || x.recognition !== "local_batch_asr" || x.correction !== "not_requested" || typeof x.user_edited !== "boolean") throw new ContractError("补识别来源格式无效");
  const int = (raw: unknown) => { if (typeof raw !== "number" || !Number.isSafeInteger(raw) || raw < 0) throw new ContractError("补识别来源范围无效"); return raw; };
  const hash = (raw: unknown) => { if (typeof raw !== "string" || !/^[a-f0-9]{64}$/i.test(raw)) throw new ContractError("补识别来源摘要无效"); return raw; };
  const startSample = int(x.start_sample), endSample = int(x.end_sample), candidateVersion = int(x.candidate_version);
  if (endSample <= startSample || candidateVersion < 1) throw new ContractError("补识别来源版本或范围无效");
  return { jobId: requiredString(x.job_id, "recovery_provenance.job_id"), track: x.track, epoch: int(x.epoch), startSample, endSample,
    audioDigest: hash(x.audio_digest), coverageDigest: hash(x.coverage_digest), candidateVersion, timing: x.timing, recognition: x.recognition, correction: x.correction, userEdited: x.user_edited };
}

export function parseLiveAnalysisProfile(value: unknown): LiveAnalysisProfile {
  // Existing meetings without the new field retain their original answering mode.
  if (value === undefined) return "legacy";
  if (value === "participation" || value === "legacy") return value;
  throw new ContractError("本场帮助方式无效，请刷新会议状态；不会自动切换分析方式。");
}

export function parseSegment(value: unknown, index: number): TranscriptSegment {
  const item = record(value, `segments[${index}]`);
  const text = requiredString(item.text, `segments[${index}].text`);
  return {
    meetingId: requiredString(first(item, "meeting_id", "meetingId"), `segments[${index}].meeting_id`),
    segmentId: requiredString(first(item, "segment_id", "segmentId"), `segments[${index}].segment_id`),
    finalId: requiredString(first(item, "final_id", "finalId"), `segments[${index}].final_id`),
    transcriptSeq: requiredNumber(first(item, "transcript_seq", "transcriptSeq"), `segments[${index}].transcript_seq`),
    text,
    recoveryJobId: optionalString(first(item, "recovery_job_id", "recoveryJobId")) ?? undefined,
    recoveryProvenance: recoveryProvenance(first(item, "recovery_provenance", "recoveryProvenance")),
    normalizedText: optionalString(first(item, "normalized_text", "normalizedText")) ?? text,
    startedAtMs: optionalNumber(first(item, "started_at_ms", "startedAtMs")),
    endedAtMs: optionalNumber(first(item, "ended_at_ms", "endedAtMs")),
    sourceTrack: optionalString(first(item, "source_track", "sourceTrack")) as TranscriptSegment["sourceTrack"],
    revision: optionalNumber(item.revision) ?? 1,
    evidenceHash: optionalString(first(item, "evidence_hash", "evidenceHash")) ?? "",
    speakerId: optionalString(first(item, "speaker_id", "speakerId")),
    speakerLabel: optionalString(first(item, "speaker_label", "speakerLabel")),
    speakerConfidence: optionalNumber(first(item, "speaker_confidence", "speakerConfidence")),
    speakerAttributionRevision: nonNegativeInteger(
      first(item, "speaker_attribution_revision", "speakerAttributionRevision"),
      `segments[${index}].speaker_attribution_revision`,
    ),
    speakerAttributionSource: optionalString(
      first(item, "speaker_attribution_source", "speakerAttributionSource"),
    ),
    speakerAttributionReason: optionalString(
      first(item, "speaker_attribution_reason", "speakerAttributionReason"),
    ),
    correctionStatus: optionalString(first(item, "correction_status", "correctionStatus")) ?? "pending",
    correctionBeforeText: optionalString(first(item, "correction_before_text", "correctionBeforeText")),
    correctionAfterText: optionalString(first(item, "correction_after_text", "correctionAfterText")),
    correctionErrorClass: optionalString(first(item, "correction_error_class", "correctionErrorClass")),
    correctionUpdatedAtMs: optionalNumber(first(item, "correction_updated_at_ms", "correctionUpdatedAtMs")),
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
  };
}

export function parseSemanticParagraph(value: unknown, index: number): SemanticParagraph {
  const item = record(value, `semantic_paragraphs[${index}]`);
  const status = item.status === "stable" ? "stable" : item.status === "active" ? "active" : null;
  if (!status) throw new ContractError(`semantic_paragraphs[${index}].status is unsupported`);
  return {
    meetingId: requiredString(first(item, "meeting_id", "meetingId"), `semantic_paragraphs[${index}].meeting_id`),
    paragraphId: requiredString(first(item, "paragraph_id", "paragraphId"), `semantic_paragraphs[${index}].paragraph_id`),
    revision: optionalNumber(item.revision) ?? 1,
    text: requiredString(item.text, `semantic_paragraphs[${index}].text`),
    startMs: optionalNumber(first(item, "start_ms", "startMs")),
    endMs: optionalNumber(first(item, "end_ms", "endMs")),
    status,
    checkpointIds: strings(first(item, "checkpoint_ids", "checkpointIds")),
    speakerId: optionalString(first(item, "speaker_id", "speakerId")),
    speakerLabel: optionalString(first(item, "speaker_label", "speakerLabel")),
    speakerConfidence: optionalNumber(first(item, "speaker_confidence", "speakerConfidence")),
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
  };
}

export function parseMeetingSpeaker(
  value: unknown,
  fallbackMeetingId = "",
  field = "speaker",
): MeetingSpeaker {
  const item = record(value, field);
  return {
    meetingId: optionalString(first(item, "meeting_id", "meetingId")) ?? fallbackMeetingId,
    speakerId: requiredString(first(item, "speaker_id", "speakerId"), `${field}.speaker_id`),
    speakerLabel: requiredString(first(item, "speaker_label", "speakerLabel"), `${field}.speaker_label`),
    labelSource: (optionalString(first(item, "label_source", "labelSource")) ?? "auto") as MeetingSpeaker["labelSource"],
    labelLocked: Boolean(first(item, "label_locked", "labelLocked")),
    ordinal: requiredNumber(item.ordinal, `${field}.ordinal`),
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")) ?? 0,
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? 0,
  };
}

export function parseMeetingSpeakers(value: unknown): MeetingSpeaker[] {
  const source = record(value);
  const meetingId = requiredString(first(source, "meeting_id", "meetingId"), "meeting_id");
  if (!Array.isArray(source.speakers)) throw new ContractError("speakers must be an array");
  return source.speakers.map((speaker, index) =>
    parseMeetingSpeaker(speaker, meetingId, `speakers[${index}]`));
}

export function parseOptionalSemanticParagraph(value: unknown): SemanticParagraph | null {
  return value === null || value === undefined ? null : parseSemanticParagraph(value, 0);
}

export function parsePartial(value: unknown): ActivePartial | null {
  const item = optionalRecord(value);
  if (!item) return null;
  const text = optionalString(first(item, "text", "partial_text", "partialText"));
  if (!text) return null;
  return {
    segmentId: optionalString(first(item, "segment_id", "segmentId")) ?? "active-partial",
    text,
    startedAtMs: optionalNumber(first(item, "started_at_ms", "startedAtMs")),
    endedAtMs: optionalNumber(first(item, "ended_at_ms", "endedAtMs")),
    textTruncated: optionalBoolean(first(item, "text_truncated", "textTruncated")) ?? undefined,
    sourceTextCharacters: optionalNumber(first(item, "source_text_characters", "sourceTextCharacters")),
    updatedAtMs: optionalNumber(first(item, "updated_at_ms", "updatedAtMs")) ?? Date.now(),
  };
}

export function parseSpeakerRevisionPayload(
  value: unknown,
  field: string,
  meetingId: string,
  aggregateType: string,
  aggregateId: string,
): JsonRecord {
  const payload = record(value, field);
  if (aggregateType !== "transcript_segment") {
    throw new ContractError(`${field} requires aggregate_type transcript_segment`);
  }
  const payloadMeetingId = requiredString(payload.meeting_id, `${field}.meeting_id`);
  const segmentId = requiredString(payload.segment_id, `${field}.segment_id`);
  if (payloadMeetingId !== meetingId) throw new ContractError(`${field}.meeting_id must match the event`);
  if (segmentId !== aggregateId) throw new ContractError(`${field}.segment_id must match aggregate_id`);

  const attributionRevision = nonNegativeInteger(
    payload.attribution_revision,
    `${field}.attribution_revision`,
    -1,
  );
  if (attributionRevision < 1) {
    throw new ContractError(`${field}.attribution_revision must be a positive integer`);
  }
  const runId = requiredString(payload.run_id, `${field}.run_id`);
  const speakerId = nullableString(payload.speaker_id, `${field}.speaker_id`);
  const speakerLabel = nullableString(payload.speaker_label, `${field}.speaker_label`);
  const speakerConfidence = nullableConfidence(
    payload.speaker_confidence,
    `${field}.speaker_confidence`,
  );
  if (speakerId === null && (speakerLabel !== null || speakerConfidence !== null)) {
    throw new ContractError(`${field} cannot identify or score an unknown speaker`);
  }
  if (speakerId !== null && speakerLabel === null) {
    throw new ContractError(`${field}.speaker_label is required when speaker_id is set`);
  }
  if (speakerId !== null && !/^[A-Za-z0-9._:-]{1,128}$/.test(speakerId)) {
    throw new ContractError(`${field}.speaker_id has an unsupported format`);
  }

  return {
    ...payload,
    meeting_id: payloadMeetingId,
    segment_id: segmentId,
    attribution_revision: attributionRevision,
    run_id: runId,
    speaker_id: speakerId,
    speaker_label: speakerLabel,
    speaker_confidence: speakerConfidence,
    source: requiredString(payload.source, `${field}.source`),
    reason: requiredString(payload.reason, `${field}.reason`),
  };
}

export function parseTranscriptPage(value: unknown): TranscriptPage {
  const source = record(value);
  if (!Array.isArray(source.segments)) throw new ContractError("segments must be an array");
  return {
    meetingId: requiredString(first(source, "meeting_id", "meetingId"), "meeting_id"),
    afterTranscriptSeq: requiredNumber(
      first(source, "after_transcript_seq", "afterTranscriptSeq"),
      "after_transcript_seq",
    ),
    segments: source.segments.map(parseSegment),
    hasMore: optionalBoolean(first(source, "has_more", "hasMore")) ?? false,
    nextAfterTranscriptSeq: requiredNumber(
      first(source, "next_after_transcript_seq", "nextAfterTranscriptSeq"),
      "next_after_transcript_seq",
    ),
  };
}
