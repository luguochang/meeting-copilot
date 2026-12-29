import { type AudioChunk, type MeetingAudio, type MeetingAudioSummary } from "../../domain/events";
import {
  ContractError,
  first,
  optionalBoolean,
  optionalNumber,
  optionalRecord,
  optionalString,
  record,
  requiredString,
  strings,
} from "./common";

export type AudioTrackId = "microphone" | "system_audio";

export type AudioTrackStatus =
  | "active"
  | "ready"
  | "failed"
  | "sealed"
  | "exporting"
  | "interrupted"
  | "missing"
  | "unknown"
  | (string & {});

export type MeetingAudioOverallStatus =
  | "recording"
  | "saved"
  | "assembling"
  | "failed"
  | "partial_failure"
  | "unknown";

export interface MeetingAudioTrackState {
  trackId: AudioTrackId;
  source: AudioTrackId;
  epoch: number;
  status: AudioTrackStatus;
  durationMs: number;
  chunkCount: number;
  fileSizeBytes: number;
  playbackUrl: string | null;
  errorClass: string | null;
  firstSequence: number | null;
  lastSequence: number | null;
  firstTimestampMs: number | null;
  lastTimestampMs: number | null;
}

export interface MeetingAudioDerivedSource {
  trackId: AudioTrackId;
  epoch: number;
  outputSha256: string | null;
}

export interface MeetingAudioDerivedAsset {
  assetId: string;
  meetingId: string;
  kind: string;
  derivation: string;
  status: AudioTrackStatus;
  durationMs: number;
  fileSizeBytes: number;
  playbackUrl: string | null;
  sources: MeetingAudioDerivedSource[];
  remoteUploadUsed: boolean;
  retentionPolicy: string | null;
}

export interface MeetingAudioWithTracks extends MeetingAudio {
  overallStatus: MeetingAudioOverallStatus;
  expectedTracks: AudioTrackId[];
  trackStates: MeetingAudioTrackState[];
  derivedAssets: MeetingAudioDerivedAsset[];
  mixedCreateUrl: string | null;
}

export function parseAudioStatus(value: unknown): MeetingAudioSummary["status"] {
  return value === "recording" || value === "saved" || value === "assembling" || value === "failed" || value === "partial_failure"
    ? value
    : "unknown";
}

function parseMeetingAudioOverallStatus(value: unknown): MeetingAudioOverallStatus {
  return value === "recording" || value === "saved" || value === "assembling"
    || value === "failed" || value === "partial_failure"
    ? value
    : "unknown";
}

function parseAudioTrackId(value: unknown, field: string): AudioTrackId {
  if (value === "microphone" || value === "system_audio") return value;
  throw new ContractError(`${field} must be microphone or system_audio`);
}

function parseAudioTrackStatus(value: unknown): AudioTrackStatus {
  return typeof value === "string" && value.trim() ? value.trim() : "unknown";
}

function parseMeetingAudioTrack(value: unknown, index: number): MeetingAudioTrackState {
  const item = record(value, `track_states[${index}]`);
  return {
    trackId: parseAudioTrackId(first(item, "track_id", "trackId", "track"), `track_states[${index}].track_id`),
    source: parseAudioTrackId(first(item, "source", "track_id", "trackId", "track"), `track_states[${index}].source`),
    epoch: optionalNumber(item.epoch) ?? 0,
    status: parseAudioTrackStatus(item.status),
    durationMs: optionalNumber(first(item, "duration_ms", "durationMs")) ?? 0,
    chunkCount: optionalNumber(first(item, "chunk_count", "chunkCount")) ?? 0,
    fileSizeBytes: optionalNumber(first(item, "file_size_bytes", "fileSizeBytes")) ?? 0,
    playbackUrl: optionalString(first(item, "playback_url", "playbackUrl")),
    errorClass: optionalString(first(item, "error_class", "errorClass")),
    firstSequence: optionalNumber(first(item, "first_sequence", "firstSequence")),
    lastSequence: optionalNumber(first(item, "last_sequence", "lastSequence")),
    firstTimestampMs: optionalNumber(first(item, "first_timestamp_ms", "firstTimestampMs")),
    lastTimestampMs: optionalNumber(first(item, "last_timestamp_ms", "lastTimestampMs")),
  };
}

function parseMeetingAudioDerivedSource(value: unknown, index: number): MeetingAudioDerivedSource {
  const item = record(value, `derived_assets.sources[${index}]`);
  return {
    trackId: parseAudioTrackId(first(item, "track_id", "trackId", "track"), `derived_assets.sources[${index}].track_id`),
    epoch: optionalNumber(item.epoch) ?? 0,
    outputSha256: optionalString(first(item, "output_sha256", "outputSha256")),
  };
}

export function parseMeetingAudioDerivedAsset(value: unknown): MeetingAudioDerivedAsset {
  const item = record(value, "asset");
  const rawSources = first(item, "sources");
  return {
    assetId: requiredString(first(item, "asset_id", "assetId"), "asset.asset_id"),
    meetingId: requiredString(first(item, "meeting_id", "meetingId"), "asset.meeting_id"),
    kind: optionalString(item.kind) ?? "mixed",
    derivation: optionalString(item.derivation) ?? "unknown",
    status: parseAudioTrackStatus(item.status),
    durationMs: optionalNumber(first(item, "duration_ms", "durationMs")) ?? 0,
    fileSizeBytes: optionalNumber(first(item, "file_size_bytes", "fileSizeBytes")) ?? 0,
    playbackUrl: optionalString(first(item, "playback_url", "playbackUrl")),
    sources: Array.isArray(rawSources) ? rawSources.map(parseMeetingAudioDerivedSource) : [],
    remoteUploadUsed: optionalBoolean(first(item, "remote_upload_used", "remoteUploadUsed")) ?? false,
    retentionPolicy: optionalString(first(item, "retention_policy", "retentionPolicy")),
  };
}

export function parseAudioSummary(value: unknown): MeetingAudioSummary {
  const item = optionalRecord(value) ?? {};
  return {
    status: parseAudioStatus(item.status),
    chunkCount: optionalNumber(first(item, "chunk_count", "chunkCount")) ?? 0,
    durationMs: optionalNumber(first(item, "duration_ms", "durationMs")) ?? 0,
    fileSizeBytes: optionalNumber(first(item, "file_size_bytes", "fileSizeBytes")) ?? 0,
    tracks: strings(item.tracks),
  };
}

function parseAudioChunk(value: unknown, index: number): AudioChunk {
  const item = record(value, `chunks[${index}]`);
  const status = item.status;
  return {
    track: optionalString(item.track) ?? "",
    epoch: optionalNumber(item.epoch) ?? 0,
    chunkSeq: optionalNumber(first(item, "chunk_seq", "chunkSeq")) ?? 0,
    sampleRateHz: optionalNumber(first(item, "sample_rate_hz", "sampleRateHz")) ?? 0,
    sampleCount: optionalNumber(first(item, "sample_count", "sampleCount")) ?? 0,
    durationMs: optionalNumber(first(item, "duration_ms", "durationMs")) ?? 0,
    fileSizeBytes: optionalNumber(first(item, "file_size_bytes", "fileSizeBytes")) ?? 0,
    status: status === "committed" || status === "missing" || status === "corrupted" ? status : "unknown",
    createdAtMs: optionalNumber(first(item, "created_at_ms", "createdAtMs")),
  };
}

export function parseMeetingAudio(value: unknown): MeetingAudioWithTracks {
  const source = record(value);
  if (!Array.isArray(source.chunks)) throw new ContractError("chunks must be an array");
  const overallStatus = parseMeetingAudioOverallStatus(source.status);
  const summary = parseAudioSummary(source);
  const expectedTrackValues = first(source, "expected_tracks", "expectedTracks");
  const trackValues = first(source, "track_states", "trackStates");
  const derivedValues = first(source, "derived_assets", "derivedAssets");
  return {
    ...summary,
    meetingId: requiredString(first(source, "meeting_id", "meetingId"), "meeting_id"),
    assembled: optionalBoolean(source.assembled) ?? false,
    playbackUrl: optionalString(first(source, "playback_url", "playbackUrl")),
    format: optionalString(source.format),
    chunks: source.chunks.map(parseAudioChunk),
    status: overallStatus,
    overallStatus,
    expectedTracks: Array.isArray(expectedTrackValues)
      ? expectedTrackValues.map((track, index) => parseAudioTrackId(track, `expected_tracks[${index}]`))
      : summary.tracks.filter((track): track is AudioTrackId => (
        track === "microphone" || track === "system_audio"
      )),
    trackStates: Array.isArray(trackValues) ? trackValues.map(parseMeetingAudioTrack) : [],
    derivedAssets: Array.isArray(derivedValues) ? derivedValues.map(parseMeetingAudioDerivedAsset) : [],
    mixedCreateUrl: optionalString(first(source, "mixed_create_url", "mixedCreateUrl")),
  };
}
