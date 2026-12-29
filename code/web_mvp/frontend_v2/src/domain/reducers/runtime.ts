import { reconcileCopilot } from "../copilotV2";
import { type MeetingAction, type MeetingEvent, type MeetingSnapshot, type MeetingViewState } from "../events";
import { numberValue, stringValue } from "./fields";
import { applySpeakers, mergeTranscriptSegments } from "./transcript";

function unknownIndicator(label: string) {
  return { state: "unknown" as const, label, level: null, detail: null };
}

export function createInitialMeetingState(meetingId: string): MeetingViewState {
  return {
    meetingId,
    liveAnalysisProfile: "legacy",
    title: null,
    titleSource: "unknown",
    updatedAtMs: 0,
    lastSeq: 0,
    segments: [],
    semanticParagraphs: [],
    activeParagraph: null,
    archivedTranscript: "",
    archivedSegmentCount: 0,
    activePartial: null,
    suggestions: [],
    decisionCandidates: [],
    actionItems: [],
    risks: [],
    currentTopic: null,
    openQuestions: [],
    followUp: null,
    semanticFollowUp: null,
    coachDecision: null,
    coachHistory: [],
    recentContextHistory: [],
    minutes: null,
    approach: { cards: [], degraded: null, updatedAtMs: null },
    reviewJobs: {},
    documents: {},
    importJob: null,
    audio: { status: "unknown", chunkCount: 0, durationMs: 0, fileSizeBytes: 0, tracks: [] },
    runtime: {
      phase: "unknown",
      recording: unknownIndicator("录音状态待读取"),
      input: unknownIndicator("输入状态待读取"),
      ai: unknownIndicator("AI 状态待读取"),
      elapsedMs: null,
    },
    diagnostics: {},
    connection: "idle",
    lastSyncedAtMs: null,
    transportError: null,
    ending: false,
    endError: null,
    fullTranscript: [],
    fullTranscriptState: "idle",
    fullTranscriptError: null,
    audioDetail: null,
    audioLoadState: "idle",
    audioError: null,
    speakers: [],
    speakerLoadState: "idle",
    speakerError: null,
  };
}

export function endedRuntime(runtime: MeetingViewState["runtime"]): MeetingViewState["runtime"] {
  const recording = runtime.recording.state === "active" || runtime.recording.state === "unknown"
    ? { state: "busy" as const, label: "正在整理录音", level: null, detail: null }
    : runtime.recording;
  const input = runtime.input.state === "active" || runtime.input.state === "busy" || runtime.input.state === "unknown"
    ? { state: "idle" as const, label: "输入已结束", level: 0, detail: null }
    : runtime.input;
  return { ...runtime, phase: "ended", recording, input };
}

export function applyEnd(next: MeetingViewState): MeetingViewState {
  return {
    ...next,
    activePartial: null,
    ending: false,
    followUp: null,
    semanticFollowUp: null,
    coachDecision: null,
    audio: next.audio.status === "recording" ? { ...next.audio, status: "assembling" } : next.audio,
    copilotV2: reconcileCopilot(next.copilotV2, next.copilotV2, true),
    runtime: endedRuntime(next.runtime),
  };
}

export function applyChunk(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  const durationMs = numberValue(event.payload, "duration_ms", "durationMs") ?? 0;
  const fileSizeBytes = numberValue(event.payload, "file_size_bytes", "fileSizeBytes") ?? 0;
  const track = stringValue(event.payload, "track");
  return {
    ...next,
    audio: {
      ...next.audio,
      chunkCount: next.audio.chunkCount + 1,
      durationMs: next.audio.durationMs + durationMs,
      fileSizeBytes: next.audio.fileSizeBytes + fileSizeBytes,
      tracks: track && !next.audio.tracks.includes(track) ? [...next.audio.tracks, track] : next.audio.tracks,
    },
  };
}

export function applyAssembly(next: MeetingViewState): MeetingViewState {
  return {
    ...next,
    audio: { ...next.audio, status: "assembling" },
    runtime: {
      ...next.runtime,
      recording: { state: "busy", label: "正在整理录音", level: null, detail: null },
    },
  };
}

export function applyReady(next: MeetingViewState): MeetingViewState {
  return {
    ...next,
    audio: { ...next.audio, status: "saved" },
    runtime: {
      ...next.runtime,
      recording: { state: "idle", label: "录音已保存", level: null, detail: null },
    },
  };
}

export function applyFailure(next: MeetingViewState): MeetingViewState {
  return {
    ...next,
    audio: { ...next.audio, status: "failed" },
    runtime: {
      ...next.runtime,
      recording: { state: "error", label: "录音整理失败", level: null, detail: null },
    },
  };
}

export function applyMediaAction(state: MeetingViewState, action: MeetingAction): MeetingViewState {
  switch (action.type) {
    case "transcript.loading":
      return { ...state, fullTranscriptState: "loading", fullTranscriptError: null };
    case "transcript.received":
      if (action.meetingId !== undefined && action.meetingId !== state.meetingId) return state;
      return {
        ...state,
        fullTranscript: mergeTranscriptSegments(
          action.segments,
          state.fullTranscript,
          state.segments,
        ),
        fullTranscriptState: "ready",
        fullTranscriptError: null,
      };
    case "transcript.failed":
      return { ...state, fullTranscriptState: "error", fullTranscriptError: action.error };
    case "speakers.loading":
      return { ...state, speakerLoadState: "loading", speakerError: null };
    case "speakers.received":
      return applySpeakers(state, action.speakers);
    case "speakers.failed":
      return { ...state, speakerLoadState: "error", speakerError: action.error };
    case "speaker.renamed":
      return applySpeakers(state, [action.speaker]);
    case "audio.loading":
      return { ...state, audioLoadState: "loading", audioError: null };
    case "audio.received":
      return {
        ...state,
        audio: action.audio,
        audioDetail: action.audio,
        audioLoadState: "ready",
        audioError: null,
      };
    case "audio.failed":
      return { ...state, audioLoadState: "error", audioError: action.error };
    default:
      return state;
  }
}

export function createSnapshotForTest(overrides: Partial<MeetingSnapshot> = {}): MeetingSnapshot {
  const meetingId = overrides.meetingId ?? "meeting-test";
  return {
    ...createInitialMeetingState(meetingId),
    ...overrides,
    meetingId,
  };
}
