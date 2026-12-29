import {
  type DataDeletionScope,
  type DataGovernanceSettings,
  type DataRetentionPolicy,
  type EventsPage,
  type ImportJob,
  type MeetingChapter,
  type MeetingHistory,
  type MeetingHistoryPage,
  type MeetingInputSource,
  type MeetingPreparationInput,
  type MeetingPreparationSnapshot,
  type MeetingSnapshot,
  type MeetingSpeaker,
  type TranscriptSegment,
} from "../../domain/events";
import {
  ContractError,
  parseDataGovernanceSettings,
  parseEventsPage,
  parseImportJob,
  parseLiveAnalysisProfile,
  parseMeetingAudio,
  parseMeetingAudioDerivedAsset,
  parseMeetingCorrectionMode,
  parseMeetingHistory,
  parseMeetingHistoryPage,
  parseMeetingSnapshot,
  parseMeetingSpeaker,
  parseMeetingSpeakers,
  parseTranscriptPage,
  type MeetingAudioDerivedAsset,
  type MeetingAudioWithTracks,
} from "../schema";
import {
  type ImportReadiness,
  type ImportRecordingResult,
  type MeetingCreateOptions,
  type MeetingHistoryQuery,
} from "./contracts";
import { apiRecord, apiString, endpoint, type HttpTransport } from "./http";

function parseMeetingPreparation(value: unknown): MeetingPreparationSnapshot {
  const item = apiRecord(value, "meeting preparation");
  const inputSource = ["microphone", "system_audio", "dual_track"].includes(String(item.input_source))
    ? item.input_source as MeetingInputSource
    : "microphone";
  const presetId = ["general", "decision", "project", "interview", "brainstorm"].includes(String(item.preset_id))
    ? item.preset_id as MeetingPreparationSnapshot["presetId"]
    : "general";
  const outputFormat = ["standard", "decision_log", "action_plan", "brief"].includes(String(item.output_format))
    ? item.output_format as MeetingPreparationSnapshot["outputFormat"]
    : "standard";
  const suggestionPolicy = ["off", "low_frequency", "standard"].includes(String(item.proactive_suggestion_policy))
    ? item.proactive_suggestion_policy as MeetingPreparationSnapshot["proactiveSuggestionPolicy"]
    : "low_frequency";
  return {
    meetingId: typeof item.meeting_id === "string" ? item.meeting_id : "",
    liveAnalysisProfile: parseLiveAnalysisProfile(item.live_analysis_profile),
    correctionMode: parseMeetingCorrectionMode(item.correction_mode),
    hotwords: Array.isArray(item.hotwords) ? item.hotwords.filter((entry): entry is string => typeof entry === "string") : [],
    inputSource,
    inputDeviceId: typeof item.input_device_id === "string" ? item.input_device_id : null,
    inputDeviceName: typeof item.input_device_name === "string" ? item.input_device_name : null,
    noticeAcknowledged: item.notice_acknowledged === true,
    presetId,
    meetingGoal: typeof item.meeting_goal === "string" ? item.meeting_goal : null,
    participantRole: typeof item.participant_role === "string" ? item.participant_role : null,
    focusPoints: Array.isArray(item.focus_points) ? item.focus_points.filter((entry): entry is string => typeof entry === "string") : [],
    outputFormat,
    proactiveSuggestionPolicy: suggestionPolicy,
    version: typeof item.version === "number" ? item.version : 0,
    updatedAtMs: typeof item.updated_at_ms === "number" ? item.updated_at_ms : 0,
  };
}

export async function createMeeting(
  http: HttpTransport,
  meetingId: string,
  title?: string | null,
  inputSourceOrSignal: MeetingInputSource | AbortSignal = "microphone",
  signal?: AbortSignal,
  options?: MeetingCreateOptions,
): Promise<void> {
  const inputSource = typeof inputSourceOrSignal === "string" ? inputSourceOrSignal : "microphone";
  const requestSignal = typeof inputSourceOrSignal === "string" ? signal : inputSourceOrSignal;
  await http.request("/v2/meetings", {
    method: "POST",
    ...(options?.idempotencyKey ? { headers: { "Idempotency-Key": options.idempotencyKey } } : {}),
    body: JSON.stringify({
      meeting_id: meetingId,
      expected_duration_seconds: 3_600,
      track_count: inputSource === "dual_track" ? 2 : 1,
      ...(options?.materialSetId ? { material_set_id: options.materialSetId, expected_material_set_revision: options.expectedMaterialSetRevision } : {}),
      ...(title?.trim() ? { title: title.trim() } : {}),
    }),
    signal: requestSignal,
  });
}

export async function saveMeetingPreparation(
  http: HttpTransport,
  meetingId: string,
  preparation: MeetingPreparationInput,
  signal?: AbortSignal,
): Promise<void> {
  await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/preparation`,
    {
      method: "PUT",
      body: JSON.stringify({
        hotwords: preparation.hotwords,
        input_source: preparation.inputSource,
        input_device_id: preparation.inputDeviceId,
        input_device_name: preparation.inputDeviceName,
        notice_acknowledged: preparation.noticeAcknowledged,
        ...(preparation.liveAnalysisProfile !== undefined ? { live_analysis_profile: preparation.liveAnalysisProfile } : {}),
        ...(preparation.correctionMode !== undefined ? { correction_mode: preparation.correctionMode } : {}),
        ...(preparation.presetId ? { preset_id: preparation.presetId } : {}),
        ...(preparation.meetingGoal !== undefined ? { meeting_goal: preparation.meetingGoal } : {}),
        ...(preparation.participantRole !== undefined ? { participant_role: preparation.participantRole } : {}),
        ...(preparation.focusPoints !== undefined ? { focus_points: preparation.focusPoints } : {}),
        ...(preparation.outputFormat ? { output_format: preparation.outputFormat } : {}),
        ...(preparation.proactiveSuggestionPolicy
          ? { proactive_suggestion_policy: preparation.proactiveSuggestionPolicy }
          : {}),
      }),
      signal,
    },
  );
}

export async function getImportReadiness(http: HttpTransport, extension: string, signal?: AbortSignal): Promise<ImportReadiness> {
  const item = apiRecord(await http.request(`/v2/recording-import/readiness?extension=${encodeURIComponent(extension)}`, { signal }), "文件转写检查");
  if (item.state !== "ready" && item.state !== "unavailable" && item.state !== "unknown") throw new ContractError("未知文件转写状态");
  return {
    state: item.state, message: apiString(item.message, "文件转写状态说明"),
    ...(item.reason === "sherpa_model_missing" && { reason: item.reason }),
  };
}

export async function importRecording(http: HttpTransport, file: File, title?: string, signal?: AbortSignal, deferTranscription = false): Promise<ImportRecordingResult> {
  const form = new FormData();
  form.append("file", file, file.name);
  if (deferTranscription) form.append("defer_transcription", "true");
  if (title?.trim()) form.append("title", title.trim());
  const body = await http.request("/v2/meetings/import-audio", {
    method: "POST",
    body: form,
    signal,
  });
  if (!body || typeof body !== "object") throw new ContractError("import response must be an object");
  const rawMeetingId = (body as { meeting_id?: unknown; meeting?: { id?: unknown } }).meeting_id
    ?? (body as { meeting?: { id?: unknown } }).meeting?.id;
  const job = parseImportJob((body as { import_job?: unknown; job?: unknown }).import_job
    ?? (body as { job?: unknown }).job);
  const meetingId = typeof rawMeetingId === "string" && rawMeetingId.trim()
    ? rawMeetingId.trim()
    : job?.meetingId ?? null;
  if (!meetingId && !job?.id) throw new ContractError("import response is missing meeting_id and job_id");
  return { meetingId, job };
}

export function importOriginalUrl(http: HttpTransport, meetingId: string): string {
  return endpoint(http.baseUrl, `/v2/meetings/${encodeURIComponent(meetingId)}/import-job/original`);
}

export async function retryImportJob(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<ImportJob> {
  const body = await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/import-job/retry`,
    { method: "POST", body: JSON.stringify({}), signal },
  );
  const job = parseImportJob(
    (body as { import_job?: unknown; job?: unknown }).import_job
      ?? (body as { job?: unknown }).job,
  );
  if (!job) throw new ContractError("retry import response is missing import_job");
  return job;
}

export async function updateMeetingTitle(http: HttpTransport, meetingId: string, title: string, signal?: AbortSignal): Promise<void> {
  await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}`, {
    method: "PATCH",
    body: JSON.stringify({ title: title.trim() }),
    signal,
  });
}

export async function deleteMeeting(
  http: HttpTransport,
  meetingId: string,
  scopeOrSignal: DataDeletionScope | AbortSignal = "all",
  signal?: AbortSignal,
): Promise<void> {
  const scope = typeof scopeOrSignal === "string" ? scopeOrSignal : "all";
  const requestSignal = typeof scopeOrSignal === "string" ? signal : scopeOrSignal;
  const query = new URLSearchParams({ scope });
  await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}?${query}`, {
    method: "DELETE",
    signal: requestSignal,
  });
}

export async function getDataGovernanceSettings(http: HttpTransport, signal?: AbortSignal): Promise<DataGovernanceSettings> {
  return parseDataGovernanceSettings(await http.request("/v2/data-governance/settings", { signal }));
}

export async function updateDataGovernanceSettings(
  http: HttpTransport,
  retentionPolicy: DataRetentionPolicy,
  signal?: AbortSignal,
): Promise<DataGovernanceSettings> {
  const body = await http.request("/v2/data-governance/settings", {
    method: "PATCH",
    body: JSON.stringify({ retention_policy: retentionPolicy }),
    signal,
  });
  return parseDataGovernanceSettings(body);
}

export async function listMeetings(http: HttpTransport, signal?: AbortSignal): Promise<MeetingHistory> {
  const meetings = new Map<string, MeetingHistory["meetings"][number]>();
  let beforeUpdatedAtMs: number | null = null;
  let beforeMeetingId: string | null = null;
  for (;;) {
    const query = new URLSearchParams({ limit: "100", status: "all" });
    if (beforeUpdatedAtMs !== null && beforeMeetingId) {
      query.set("before_updated_at_ms", String(beforeUpdatedAtMs));
      query.set("before_meeting_id", beforeMeetingId);
    }
    const body = await http.request(`/v2/meetings?${query}`, { signal });
    const page = parseMeetingHistory(body);
    for (const meeting of page.meetings) meetings.set(meeting.meetingId, meeting);
    const source = body && typeof body === "object" && !Array.isArray(body)
      ? body as { has_more?: unknown; next_cursor?: unknown }
      : {};
    if (source.has_more !== true) break;
    const cursor = source.next_cursor && typeof source.next_cursor === "object" && !Array.isArray(source.next_cursor)
      ? source.next_cursor as { before_updated_at_ms?: unknown; before_meeting_id?: unknown }
      : null;
    const nextTimestamp = typeof cursor?.before_updated_at_ms === "number" ? cursor.before_updated_at_ms : null;
    const nextMeetingId = typeof cursor?.before_meeting_id === "string" ? cursor.before_meeting_id : null;
    if (nextTimestamp === null || !nextMeetingId ||
        (nextTimestamp === beforeUpdatedAtMs && nextMeetingId === beforeMeetingId)) {
      throw new ContractError("meeting history cursor did not advance");
    }
    beforeUpdatedAtMs = nextTimestamp;
    beforeMeetingId = nextMeetingId;
  }
  return { meetings: [...meetings.values()] };
}

export async function listMeetingsPage(
  http: HttpTransport,
  options: MeetingHistoryQuery = {},
  signal?: AbortSignal,
): Promise<MeetingHistoryPage> {
  const query = new URLSearchParams({
    limit: String(Math.max(1, Math.min(100, Math.trunc(options.limit ?? 12)))),
    status: options.status ?? "all",
  });
  const normalizedQuery = options.query?.trim();
  if (normalizedQuery) query.set("query", normalizedQuery);
  if (options.projectId) query.set("project_id", options.projectId);
  if (options.cursor) {
    query.set("before_updated_at_ms", String(Math.max(0, Math.trunc(options.cursor.beforeUpdatedAtMs))));
    query.set("before_meeting_id", options.cursor.beforeMeetingId);
  }
  return parseMeetingHistoryPage(await http.request(`/v2/meetings?${query}`, { signal }));
}

export async function getSnapshot(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<MeetingSnapshot> {
  const body = await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/snapshot`, { signal });
  return parseMeetingSnapshot(body);
}

export async function getTranscript(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<TranscriptSegment[]> {
  const byId = new Map<string, TranscriptSegment>();
  let cursor = 0;
  for (;;) {
    const query = new URLSearchParams({
      after_transcript_seq: String(cursor),
      limit: "500",
    });
    const body = await http.request(
      `/v2/meetings/${encodeURIComponent(meetingId)}/transcript?${query}`,
      { signal },
    );
    const page = parseTranscriptPage(body);
    for (const segment of page.segments) byId.set(segment.segmentId, segment);
    if (!page.hasMore) break;
    if (page.nextAfterTranscriptSeq <= cursor) {
      throw new ContractError("transcript cursor did not advance");
    }
    cursor = page.nextAfterTranscriptSeq;
  }
  return [...byId.values()].sort((a, b) => a.transcriptSeq - b.transcriptSeq);
}

export async function getSpeakers(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<MeetingSpeaker[]> {
  const body = await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/speakers`,
    { signal },
  );
  return parseMeetingSpeakers(body);
}

export async function renameSpeaker(
  http: HttpTransport,
  meetingId: string,
  speakerId: string,
  speakerLabel: string,
  signal?: AbortSignal,
): Promise<MeetingSpeaker> {
  const body = await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/speakers/${encodeURIComponent(speakerId)}`,
    {
      method: "PATCH",
      body: JSON.stringify({ speaker_label: speakerLabel.trim() }),
      signal,
    },
  );
  if (!body || typeof body !== "object" || Array.isArray(body) || !("speaker" in body)) {
    throw new ContractError("rename speaker response is missing speaker");
  }
  return parseMeetingSpeaker((body as { speaker: unknown }).speaker, meetingId);
}

export async function getEvents(http: HttpTransport, meetingId: string, afterSeq: number, signal?: AbortSignal): Promise<EventsPage> {
  const query = new URLSearchParams({ after_seq: String(Math.max(0, Math.trunc(afterSeq))) });
  const body = await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/events?${query}`, { signal });
  return parseEventsPage(body);
}

export async function getAudio(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<MeetingAudioWithTracks> {
  const body = await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/audio`, { signal });
  const audio = parseMeetingAudio(body);
  return {
    ...audio,
    playbackUrl: audio.playbackUrl ? endpoint(http.baseUrl, audio.playbackUrl) : null,
    trackStates: audio.trackStates.map((track) => ({
      ...track,
      playbackUrl: track.playbackUrl ? endpoint(http.baseUrl, track.playbackUrl) : null,
    })),
    derivedAssets: audio.derivedAssets.map((asset) => ({
      ...asset,
      playbackUrl: asset.playbackUrl ? endpoint(http.baseUrl, asset.playbackUrl) : null,
    })),
    mixedCreateUrl: audio.mixedCreateUrl ? endpoint(http.baseUrl, audio.mixedCreateUrl) : null,
  };
}

export async function createMixedAudio(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<MeetingAudioDerivedAsset> {
  const body = await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/audio/mixed`, {
    method: "POST",
    body: JSON.stringify({}),
    signal,
  });
  if (!body || typeof body !== "object" || Array.isArray(body) || !("asset" in body)) {
    throw new ContractError("mixed audio response is missing asset");
  }
  const asset = parseMeetingAudioDerivedAsset((body as { asset: unknown }).asset);
  return {
    ...asset,
    playbackUrl: asset.playbackUrl ? endpoint(http.baseUrl, asset.playbackUrl) : null,
  };
}

export async function endMeeting(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<void> {
  await http.request(`/v2/meetings/${encodeURIComponent(meetingId)}/end`, {
    method: "POST",
    body: JSON.stringify({ action: "end_and_review" }),
    signal,
  });
}

export async function getMeetingPreparation(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<MeetingPreparationSnapshot> {
  return parseMeetingPreparation(await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/preparation`,
    { signal },
  ));
}

export async function getMeetingPreparationVersions(http: HttpTransport, meetingId: string, signal?: AbortSignal): Promise<MeetingPreparationSnapshot[]> {
  const body = apiRecord(await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/preparation/versions`,
    { signal },
  ), "meeting preparation versions");
  if (!Array.isArray(body.versions)) throw new ContractError("meeting preparation versions must be an array");
  return body.versions.map(parseMeetingPreparation);
}

export async function getChapters(http: HttpTransport, meetingId: string, query = "", signal?: AbortSignal): Promise<MeetingChapter[]> {
  const params = new URLSearchParams();
  if (query.trim()) params.set("query", query.trim());
  const body = apiRecord(await http.request(
    `/v2/meetings/${encodeURIComponent(meetingId)}/chapters${params.size ? `?${params}` : ""}`,
    { signal },
  ), "chapters response");
  if (!Array.isArray(body.chapters)) throw new ContractError("chapters must be an array");
  return body.chapters.map((raw) => {
    const item = apiRecord(raw, "chapter");
    return {
      chapterId: apiString(item.chapter_id, "chapter_id"),
      index: typeof item.index === "number" ? item.index : 0,
      title: apiString(item.title, "chapter title"),
      text: typeof item.text === "string" ? item.text : "",
      startMs: typeof item.start_ms === "number" ? item.start_ms : null,
      endMs: typeof item.end_ms === "number" ? item.end_ms : null,
      paragraphIds: Array.isArray(item.paragraph_ids) ? item.paragraph_ids.map(String) : [],
      evidenceSegmentIds: Array.isArray(item.evidence_segment_ids) ? item.evidence_segment_ids.map(String) : [],
    };
  });
}
