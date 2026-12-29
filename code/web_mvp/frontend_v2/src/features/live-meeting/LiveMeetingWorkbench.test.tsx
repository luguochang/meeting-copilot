import type { KnowledgeApi } from "../../api/knowledge";
import type { MaterialsApi, MaterialSet } from "../../api/materials";
import { MATERIAL_START_KEY } from "./materialStartAttempt";
import { beginAttempt, meetingStore } from "./meetingAttempts";
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { useMeetingProjection } from "../../app/useMeetingProjection";
import userEvent from "@testing-library/user-event";
import { ApiError, HttpMeetingApi, type MeetingApi } from "../../api/client";
import { PollingEventTransport, type MeetingEventTransport } from "../../api/eventTransport";
import type { FormalAiProvenance, MeetingSnapshot } from "../../domain/events";
import { LiveMeetingWorkbench } from "./LiveMeetingWorkbench";
import { parseMeetingSnapshot } from "../../api/schema";
import type { BrowserMicrophoneController } from "./useBrowserMicrophone";
import { correctionCapabilityFixture, requestedCorrectionMode } from "../../test/correctionCapabilityFixture";

class WorkbenchProbeAudioContext {
  readonly state = "running" as AudioContextState;
  resume = vi.fn().mockResolvedValue(undefined);
  close = vi.fn().mockResolvedValue(undefined);
  createAnalyser = vi.fn(() => ({
    fftSize: 1_024,
    getFloatTimeDomainData: (values: Float32Array) => values.fill(0.05),
  }) as unknown as AnalyserNode);
  createMediaStreamSource = vi.fn(() => ({ connect: vi.fn() }) as unknown as MediaStreamAudioSourceNode);
}

beforeEach(() => {
  window.localStorage.removeItem("talktrace.recording_notice_ack");
  sessionStorage.removeItem(MATERIAL_START_KEY);
  for (let index = window.localStorage.length - 1; index >= 0; index--) {
    const key = window.localStorage.key(index);
    if (key?.startsWith("talktrace-material-draft:v1:")) window.localStorage.removeItem(key);
  }
  delete window.__TAURI__;
  delete window.__TAURI_INTERNALS__;
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
    if (String(input).startsWith("/providers/asr/correction-capability?")) return Promise.resolve(new Response(JSON.stringify(correctionCapabilityFixture(requestedCorrectionMode(String(input)))), { status: 200, headers: { "content-type": "application/json" } }));
    if (String(input).endsWith("/v2/storage/preflight")) {
      return Promise.resolve(new Response(JSON.stringify({
        allowed: true,
        writable_capacity_bytes: 4 * 1024 ** 3,
        estimated_meeting_bytes: 110 * 1024 ** 2,
      }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }));
    }
    return Promise.resolve(new Response(JSON.stringify({
      llm: { configured: true, model: "gpt-test" },
      asr: { realtime_asr_available: true, realtime_providers: ["funasr_realtime"] },
    }), {
      status: 200,
      headers: { "content-type": "application/json" },
    }));
  }));
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: {
      enumerateDevices: vi.fn().mockResolvedValue([
        {
          kind: "audioinput",
          deviceId: "mic-1",
          label: "MacBook Microphone",
          groupId: "group-1",
          toJSON: () => ({}),
        },
      ]),
      getUserMedia: vi.fn().mockResolvedValue({
        getAudioTracks: () => [{ readyState: "live" }],
        getTracks: () => [{ stop: vi.fn() }],
      }),
    },
  });
  vi.stubGlobal("AudioContext", WorkbenchProbeAudioContext);
});

async function completeDialogMicrophoneCheck(dialog: HTMLElement) {
  vi.useFakeTimers();
  fireEvent.click(within(dialog).getByRole("button", { name: "检查麦克风" }));
  await act(async () => {
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(2_600);
  });
  vi.useRealTimers();
  expect(within(dialog).getByText("正常收到声音，麦克风可用")).toBeVisible();
}

async function confirmMeetingPreflight(user: ReturnType<typeof userEvent.setup>, command = "开始会议") {
  await user.click(await screen.findByRole("button", { name: command }));
  const dialog = await screen.findByRole("dialog", { name: "准备开始会议" });
  await within(dialog).findByText("本地中文实时识别可用");
  await completeDialogMicrophoneCheck(dialog);
  const consent = within(dialog).getByLabelText<HTMLInputElement>("我已告知参会者并确认可以录音");
  if (!consent.checked) await user.click(consent);
  await user.click(within(dialog).getByRole("button", { name: "开始会议" }));
}

function formalAi(
  suffix: string,
  quote = "支付服务周五上线但是负责人还没定",
): FormalAiProvenance {
  return {
    source: "llm_first",
    jobId: `job-${suffix}`,
    batchId: "batch-1",
    provider: "openai_compatible_gateway",
    model: "fixture-model",
    llmCalled: true,
    evidence: {
      segmentIds: ["segment-1"],
      quote,
      evidenceHash: "hash-1",
      stateRevision: 1,
    },
  };
}

function realSnapshot(): MeetingSnapshot {
  return {
    meetingId: "meeting-1",
    title: "支付服务发布评审",
    lastSeq: 4,
    segments: [
      {
        meetingId: "meeting-1",
        segmentId: "segment-1",
        finalId: "final-1",
        transcriptSeq: 1,
        text: "支付服务周五上线但是负责人还没定",
        normalizedText: "支付服务周五上线，但是负责人还没确定。",
        startedAtMs: 2_000,
        endedAtMs: 6_000,
        revision: 2,
        evidenceHash: "hash-1",
        createdAtMs: 6_100,
        updatedAtMs: 7_000,
      },
    ],
    activePartial: { segmentId: "partial-1", text: "回滚窗口我们还需要再确认", startedAtMs: 7_000, updatedAtMs: 8_000 },
    suggestions: [
      {
        suggestionId: "suggestion-1",
        meetingId: "meeting-1",
        jobId: "job-1",
        generationId: "generation-1",
        evidenceSegmentId: "segment-1",
        evidenceTranscriptSeq: 1,
        evidenceHash: "hash-1",
        stateRevision: 1,
        status: "committed",
        draftText: "请确认发布负责人。",
        draftSeq: 2,
        text: "谁负责本次上线，并在什么条件下执行回滚？",
        finalDraftSeq: 2,
        feedback: null,
        createdAtMs: 7_100,
        updatedAtMs: 7_800,
        committedAtMs: 7_800,
        formalAi: formalAi("suggestion-1"),
      },
    ],
    decisionCandidates: [
      {
        id: "decision-1",
        text: "先灰度 5%",
        status: "candidate",
        confidence: 0.86,
        evidenceSegmentIds: ["segment-1"],
        evidenceSpans: [{
          segmentId: "segment-1",
          transcriptSeq: 1,
          startMs: 2_000,
          endMs: 6_000,
          quote: "支付服务周五上线但是负责人还没定",
        }],
        updatedAtMs: 7_200,
        formalAi: formalAi("decision-1"),
      },
      {
        id: "decision-2",
        text: "错误率超过 1% 就回滚",
        status: "confirmed",
        confidence: 0.94,
        evidenceSegmentIds: ["segment-1"],
        evidenceSpans: [],
        updatedAtMs: 7_300,
        formalAi: formalAi("decision-2"),
      },
    ],
    actionItems: [{
      id: "action-1",
      text: "补充回滚演练",
      status: "candidate",
      confidence: 0.81,
      evidenceSegmentIds: ["segment-1"],
      evidenceSpans: [],
      owner: "张三",
      deadline: "周五",
      updatedAtMs: 7_400,
      formalAi: formalAi("action-1"),
    }],
    risks: [{
      id: "risk-1",
      text: "P99 延迟可能超标",
      status: "candidate",
      confidence: 0.75,
      evidenceSegmentIds: ["segment-1"],
      evidenceSpans: [],
      mitigation: "超过 900ms 立即回滚",
      updatedAtMs: 7_500,
      formalAi: formalAi("risk-1"),
    }],
    currentTopic: {
      id: "topic-1",
      text: "支付服务上线安排",
      status: "active",
      evidenceSegmentIds: ["segment-1"],
      updatedAtMs: 7_000,
      formalAi: formalAi("topic-1"),
    },
    openQuestions: [
      {
        id: "question-1",
        text: "上线负责人是谁？",
        status: "open",
        evidenceSegmentIds: ["segment-1"],
        updatedAtMs: 7_000,
        formalAi: formalAi("question-1"),
      },
    ],
    coachHistory: [],
    recentContextHistory: [],
    minutes: null,
    approach: { cards: [], degraded: null, updatedAtMs: null },
    reviewJobs: {},
    audio: { status: "recording", chunkCount: 1, durationMs: 5_000, fileSizeBytes: 160_000, tracks: ["microphone"] },
    runtime: {
      phase: "live",
      recording: { state: "active", label: "录音中", level: null, detail: "WAV 正在保存" },
      input: { state: "active", label: "有声音", level: 0.72, detail: null },
      ai: { state: "busy", label: "整理中", level: null, detail: null },
      elapsedMs: 18_000,
    },
    diagnostics: { provider_mode: "remote", acceptance_gate: "open", mock: false },
  };
}

function dependencies() {
  const api: MeetingApi = {
    createMeeting: vi.fn().mockResolvedValue(undefined),
    saveMeetingPreparation: vi.fn().mockResolvedValue(undefined),
    importRecording: vi.fn().mockResolvedValue({ meetingId: "imported-meeting" }),
    retryImportJob: vi.fn().mockResolvedValue({
      id: "import-job-1",
      meetingId: "imported-meeting",
      status: "pending",
      stage: "reading",
      progress: 0,
      errorClass: null,
      errorMessage: null,
      retryable: false,
      updatedAtMs: Date.now(),
    }),
    updateMeetingTitle: vi.fn().mockResolvedValue(undefined),
    deleteMeeting: vi.fn().mockResolvedValue(undefined),
    listMeetings: vi.fn().mockResolvedValue({ meetings: [] }),
    getSnapshot: vi.fn().mockResolvedValue(realSnapshot()),
    getTranscript: vi.fn().mockResolvedValue(realSnapshot().segments),
    getSpeakers: vi.fn().mockResolvedValue([]),
    renameSpeaker: vi.fn().mockImplementation(async (meetingId, speakerId, speakerLabel) => ({
      meetingId,
      speakerId,
      speakerLabel,
      ordinal: 1,
      createdAtMs: 1_000,
      updatedAtMs: 2_000,
    })),
    getEvents: vi.fn().mockResolvedValue({
      meetingId: "meeting-1",
      afterSeq: 4,
      lastSeq: 4,
      events: [],
      hasMore: false,
      nextAfterSeq: 4,
    }),
    getAudio: vi.fn().mockResolvedValue({
      meetingId: "meeting-1",
      status: "saved",
      chunkCount: 1,
      durationMs: 5_000,
      fileSizeBytes: 160_000,
      tracks: ["microphone"],
      assembled: true,
      playbackUrl: "/audio.wav",
      format: "wav",
      chunks: [],
    }),
    exportMeeting: vi.fn().mockResolvedValue(undefined),
    exportDiagnosticBundle: vi.fn().mockResolvedValue(undefined),
    saveReviewDocument: vi.fn().mockImplementation(async (meetingId, kind, expectedRevision, contentJson) => ({
      documentId: `${meetingId}-${kind}`,
      meetingId,
      kind,
      revision: expectedRevision + 1,
      sourceRevision: null,
      contentJson,
      aiVersion: 1,
      userVersion: 1,
      source: "user_final",
      dirtyState: null,
      updatedAtMs: Date.now(),
    })),
    getDocumentRevisions: vi.fn().mockResolvedValue([]),
    regenerateDocument: vi.fn().mockResolvedValue(undefined),
    retryReviewJob: vi.fn().mockResolvedValue(undefined),
    retryTranscriptCorrection: vi.fn().mockResolvedValue(undefined),
    endMeeting: vi.fn().mockResolvedValue(undefined),
    saveSuggestionFeedback: vi.fn().mockResolvedValue(undefined),
    saveFactStatus: vi.fn().mockResolvedValue(undefined),
    markUiRendered: vi.fn().mockResolvedValue(undefined),
  };
  const transport: MeetingEventTransport = {
    kind: "poll",
    subscribe(subscription) {
      subscription.onConnection("live");
      return () => undefined;
    },
  };
  return { api, transport };
}

function microphoneController(
  overrides: Partial<BrowserMicrophoneController["state"]> = {},
): BrowserMicrophoneController {
  return {
    state: {
      phase: "idle",
      asrReady: false,
      inputLevel: 0,
      elapsedMs: null,
      activePartial: null,
      error: null,
      statusMessage: "尚未开始录音",
      droppedFrames: 0,
      ...overrides,
    },
    start: vi.fn().mockResolvedValue(undefined),
    togglePause: vi.fn(),
    end: vi.fn().mockResolvedValue(undefined),
    acknowledgeCommitted: vi.fn(),
  };
}

function preparedMaterials(): MaterialsApi {
  const draft: MaterialSet = { id: "prepared-set", state: "draft", meeting_id: null, revision: 4, context_revision: 1 };
  return {
    create: vi.fn(), get: vi.fn(async () => ({ material_set: draft, attachments: [] })),
    getForMeeting: vi.fn(async () => null), forMeeting: vi.fn(async (id) => ({ ...draft, state: "bound" as const, meeting_id: id, revision: 5 })),
    upload: vi.fn(), detail: vi.fn(), spans: vi.fn(), save: vi.fn(), use: vi.fn(), retry: vi.fn(), cancel: vi.fn(), remove: vi.fn(), removeDraft: vi.fn(), source: vi.fn(),
  };
}

describe("LiveMeetingWorkbench", () => {
  it("refreshes pending historical corrections outside the ended meeting snapshot window", async () => {
    const { api, transport } = dependencies();
    const base = realSnapshot();
    const pending = { ...base.segments[0], segmentId: "early", transcriptSeq: 1, correctionStatus: "processing", correctionUpdatedAtMs: 20 };
    const verified = { ...pending, correctionStatus: "no_change", correctionUpdatedAtMs: 30 };
    const recent = { ...verified, segmentId: "recent", transcriptSeq: 2 };
    const ended = { ...base, lastSeq: 43, runtime: { ...base.runtime, phase: "ended" as const }, segments: [recent] };
    vi.mocked(api.getSnapshot).mockResolvedValue(ended);
    vi.mocked(api.getTranscript).mockResolvedValueOnce([pending, recent]).mockResolvedValue([verified, recent]);
    const view = renderHook(() => useMeetingProjection("meeting-1", api, transport));
    await waitFor(() => expect(view.result.current.state.fullTranscript[0]?.correctionStatus).toBe("processing"));
    await act(async () => { await view.result.current.actions.refresh(); });
    expect(view.result.current.state.fullTranscript[0].correctionStatus).toBe("no_change");
    await act(async () => { await view.result.current.actions.refresh(); });
    expect(api.getTranscript).toHaveBeenCalledTimes(2);
  });

  it.each(["busy", "idle"] as const)("uses this meeting's %s transcript state and waits without confirmed input", async (transcriptState) => {
    const { api, transport } = dependencies();
    const snapshot = realSnapshot();
    const label = transcriptState === "busy" ? "精修模型加载中，草稿已保留" : "等待正式文字";
    vi.mocked(api.getSnapshot).mockResolvedValue({ ...snapshot, segments: [], suggestions: [],
      followUp: null, coachDecision: null, runtime: {
        ...snapshot.runtime, ai: { ...snapshot.runtime.ai, capabilities: {
          transcript: { state: transcriptState, label, detail: null, level: null },
          proactive_suggestions: { state: "idle", label: "Pi 教练监听中", detail: null, level: null },
        } },
      } });
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport}
      microphoneController={microphoneController({ phase: "recording", inputLevel: 0.05, asrReady: true })} />);
    expect(await screen.findByText("教练等待确认文字")).toBeVisible();
    expect(screen.queryByText("Pi 教练监听中")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "我可以问什么" })).toBeEnabled();
    if (transcriptState === "busy") expect(screen.getByText("录音正常 · 识别准备中")).toBeVisible();
    fireEvent.click(screen.getByTitle("查看录音、声音、识别、精修、说话人、模型和任务详情"));
    expect(screen.getByText(label)).toBeVisible();
  });

  it("keeps an actual busy coach task visible while its transcript is loading", async () => {
    const { api, transport } = dependencies();
    const snapshot = realSnapshot();
    vi.mocked(api.getSnapshot).mockResolvedValue({ ...snapshot, segments: [], suggestions: [],
      followUp: null, coachDecision: null, runtime: {
        ...snapshot.runtime, ai: { ...snapshot.runtime.ai, capabilities: {
          transcript: { state: "busy", label: "精修模型加载中", detail: null, level: null },
          proactive_suggestions: { state: "busy", label: "正在处理本次主动请求", detail: null, level: null },
        } },
      } });
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport}
      microphoneController={microphoneController()} />);
    expect(await screen.findByText("正在处理本次主动请求")).toBeVisible();
    expect(screen.queryByText("教练等待确认文字")).not.toBeInTheDocument();
  });

  it("shows the restored tail when the same segment's durable span is incomplete", async () => {
    const { api, transport } = dependencies();
    const snapshot = realSnapshot();
    vi.mocked(api.getSnapshot).mockResolvedValue({ ...snapshot, activePartial: {
      segmentId: "segment-1", text: "支付服务周五上线但是负责人还没定；新增恢复尾部。",
      startedAtMs: 2_000, endedAtMs: 8_000, updatedAtMs: 10_000,
    } });
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport}
      microphoneController={microphoneController()} />);
    expect(await screen.findByLabelText("未确认识别草稿")).toHaveTextContent("新增恢复尾部。");
  });

  it("keeps a parsed truncated prefix preview with an unconfirmed tail visible", async () => {
    const { api, transport } = dependencies();
    const snapshot = realSnapshot();
    const text = "甲".repeat(4_000);
    const activePartial = parseMeetingSnapshot({ meeting_id: "meeting-1", last_seq: 0,
      segments: [], suggestions: [], active_partial: { segment_id: "segment-1", text,
        started_at_ms: 2_000, ended_at_ms: 8_000, updated_at_ms: 10_000,
        text_truncated: true, source_text_characters: 5_000,
      } }).activePartial;
    vi.mocked(api.getSnapshot).mockResolvedValue({ ...snapshot, activePartial,
      segments: [{ ...snapshot.segments[0], text, normalizedText: text }] });
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport}
      microphoneController={microphoneController()} />);
    expect(await screen.findByLabelText("未确认识别草稿")).toBeVisible();
  });

  it("shows the coach waiting for confirmed input when transcription is blocked", async () => {
    const { api, transport } = dependencies();
    const snapshot = realSnapshot();
    vi.mocked(api.getSnapshot).mockResolvedValue({ ...snapshot, segments: [], suggestions: [],
      followUp: null, coachDecision: null, runtime: {
        ...snapshot.runtime, ai: { ...snapshot.runtime.ai, capabilities: {
          transcript: { state: "paused", label: "精修暂不可用", detail: "识别草稿未确认", level: null, errorClass: "asr_capacity_unavailable" },
          proactive_suggestions: { state: "idle", label: "Pi 教练监听中", detail: null, level: null },
        } },
      } });
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport}
      microphoneController={microphoneController()} />);
    expect(await screen.findByText("教练等待确认文字")).toBeVisible();
    expect(screen.queryByText("Pi 教练监听中")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "我可以问什么" })).toBeEnabled();
  });

  it("shows this meeting's restored draft without leaking another meeting's microphone partial", async () => {
    const { api, transport } = dependencies();
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport}
      activeCaptureMeetingId="meeting-other" microphoneController={microphoneController({
        phase: "recording", activePartial: { segmentId: "other-partial", text: "另一场的声音草稿", startedAtMs: 1, updatedAtMs: 2 },
      })} />);
    expect(await screen.findByText("回滚窗口我们还需要再确认")).toBeVisible();
    expect(screen.queryByText("另一场的声音草稿")).not.toBeInTheDocument();
    expect(screen.getByLabelText("未确认识别草稿")).toBeVisible();
  });

  it("refreshes same-sequence understanding and an automatic timeout without capture/events, keeping an explicit manual request independent", async () => {
    vi.useFakeTimers();
    const { api, transport } = dependencies();
    const capture = microphoneController();
    const previousFetch = globalThis.fetch;
    let stage = 0;
    let manualRequested = false;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/coach/request")) {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toMatchObject({ intent: "ask_question", request: "", answer_id: null });
        manualRequested = true;
        return new Response(JSON.stringify({ job: { id: "manual-after-timeout" } }), { status: 202, headers: { "content-type": "application/json" } });
      }
      if (String(input).endsWith("/snapshot")) return new Response(JSON.stringify({
        meeting_id: "meeting-1", title: "合成自然触发状态", last_seq: 4, live_analysis_profile: "participation",
        segments: realSnapshot().segments, suggestions: [],
        jobs: [...(stage === 3 ? [{ id: "automatic-current", status: "succeeded" }] : []), ...(manualRequested ? [{ id: "manual-after-timeout", status: "pending" }] : [])],
        coach_decision: stage === 3 ? { job_id: "automatic-current", decision_id: "automatic-decision", status: "timed_out", status_reason: "provider_timeout", analysis_kind: "participation" } : null,
        runtime: { phase: "live", recording: { state: "idle" }, input: { state: "idle" }, ai: { state: "idle", capabilities: {
          proactive_suggestions: stage === 2 ? { state: "busy", label: "现场建议正在检查" }
            : stage === 3 ? { state: "error", label: "Pi 补充暂不可用", detail: "旧补充错误" }
              : { state: "idle", label: "Pi 教练等待录音" },
          discussion_state: { state: stage === 1 ? "busy" : stage >= 2 ? "active" : "idle", decision: stage === 1 ? "running" : stage >= 2 ? "succeeded" : "not_started", label: "安全宿主状态", job_id: stage ? "current-understanding" : null, topic_id: "topic-current", analysis_basis_revision: 2, input_transcript_seq: 1, last_semantic_seq: stage >= 2 ? 1 : 0 },
        } } },
      }), { status: 200, headers: { "content-type": "application/json" } });
      return previousFetch(input, init);
    });
    vi.stubGlobal("fetch", fetcher);
    const http = new HttpMeetingApi();
    api.getSnapshot = vi.fn((id, signal) => http.getSnapshot(id, signal));
    api.requestRealtimeCoach = (id, request, answerId, signal, options) => http.requestRealtimeCoach(id, request, answerId, signal, options);
    api.getCoachRequestStatus = (id, jobId, signal) => http.getCoachRequestStatus(id, jobId, signal);
    const view = render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
    try {
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(screen.getByRole("status", { name: "当前讨论的理解状态" })).toHaveTextContent("等待下一轮讨论理解");
      expect(api.getSnapshot).toHaveBeenCalledOnce();
      stage = 1;
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(screen.getByRole("status", { name: "当前讨论的理解状态" })).toHaveTextContent("正在理解本轮讨论");
      stage = 2;
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(screen.getByRole("status", { name: "当前讨论的理解状态" })).toHaveTextContent("讨论状态已更新");
      expect(screen.getByRole("status", { name: "当前会议的 Pi 状态" })).toHaveTextContent("正在结合本场讨论分析");
      stage = 3;
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(api.getSnapshot).toHaveBeenCalledTimes(4);
      expect(screen.getByRole("status", { name: "当前讨论的理解状态" })).toHaveTextContent("这不代表已生成新的建议");
      expect(screen.getByRole("status", { name: "当前会议的 Pi 状态" })).toHaveTextContent("本次建议未及时生成，可重试");
      expect(screen.queryByText("Pi 教练等待录音")).not.toBeInTheDocument();
      expect(screen.queryByText("正在积累讨论内容")).not.toBeInTheDocument();
      expect(screen.queryByTestId("follow-up-card")).not.toBeInTheDocument();
      expect(fetcher.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
      expect(capture.start).not.toHaveBeenCalled();
      await act(async () => { fireEvent.click(screen.getByRole("button", { name: "我可以问什么" })); await vi.advanceTimersByTimeAsync(0); });
      expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
      expect(screen.getByRole("status", { name: "当前会议的 Pi 状态" })).toHaveTextContent("本次建议未及时生成，可重试");
      expect(screen.getByText("我可以问什么 · 正在结合当前讨论分析")).toBeVisible();
      expect(capture.start).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      sessionStorage.removeItem("talktrace-contribution:meeting-1");
      vi.useRealTimers();
    }
  });

  it.each(["failed", "retry_wait"] as const)("renders current discussion %s from HttpMeetingApi even when the old coach is listening and bounded jobs are empty", async (phase) => {
    const { api, transport } = dependencies();
    const capture = microphoneController();
    const previousFetch = globalThis.fetch;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/snapshot")) return new Response(JSON.stringify({
        meeting_id: "meeting-1", title: "合成需求评审", last_seq: 4, live_analysis_profile: "participation",
        segments: realSnapshot().segments, suggestions: [], jobs: [],
        runtime: { phase: "live", recording: { state: "idle" }, input: { state: "idle" }, ai: { state: "paused", capabilities: {
          proactive_suggestions: { state: "idle", label: "Pi 教练监听中" },
          discussion_state: { state: phase === "failed" ? "paused" : "idle", decision: phase,
            error_class: phase === "failed" ? "evidence_rejected" : null, label: "安全宿主标签", detail: "宿主状态说明",
            job_id: "understand-current", topic_id: "current-topic", analysis_basis_revision: 4, input_transcript_seq: 1, last_semantic_seq: 0 },
        } } },
      }), { status: 200, headers: { "content-type": "application/json" } });
      return previousFetch(input, init);
    });
    vi.stubGlobal("fetch", fetcher);
    const http = new HttpMeetingApi();
    api.getSnapshot = vi.fn((id, signal) => http.getSnapshot(id, signal));
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
    const status = await screen.findByRole("status", { name: "当前讨论的理解状态" });
    expect(status).toHaveTextContent(phase === "failed" ? "未通过依据核对" : "等待后台重试，当前未在执行");
    expect(status).toHaveTextContent("原文已保留");
    expect(screen.getByText("支付服务周五上线，但是负责人还没确定。")).toBeVisible();
    expect(screen.queryByText("正在积累讨论内容")).not.toBeInTheDocument();
    expect(screen.queryByText(/正在结合本场讨论分析/)).not.toBeInTheDocument();
    expect(capture.start).not.toHaveBeenCalled();
    expect(api.createMeeting).not.toHaveBeenCalled();
    expect(fetcher.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  });

  it("marks a backend-live meeting without a browser stream as recoverable", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphoneController()}
      />,
    );

    const warning = await screen.findByRole("alert");
    expect(warning).toHaveTextContent("会议录音待恢复");
    expect(warning).toHaveTextContent("浏览器无法自动恢复上次的声音权限");

    await user.click(within(warning).getByRole("button", { name: "恢复录音" }));
    expect(await screen.findByRole("dialog", { name: "准备开始会议" })).toBeVisible();
  });

  it("keeps a meeting with a fresh capture lease read-only in another window", async () => {
    const { api, transport } = dependencies();
    const snapshot = realSnapshot();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...snapshot,
      runtime: {
        ...snapshot.runtime,
        capture: {
          state: "active",
          activeTrackCount: 1,
          trackCount: 1,
          lastHeartbeatAtMs: 10_000,
          leaseUntilMs: 40_000,
        },
      },
    });

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphoneController()}
      />,
    );

    const status = (await screen.findByText("另一窗口正在录音")).closest('[role="status"]');
    expect(status).not.toBeNull();
    expect(status).toHaveTextContent("另一窗口正在录音");
    expect(status).toHaveTextContent("避免重复占用麦克风或覆盖录音");
    expect(screen.queryByRole("button", { name: "恢复录音" })).toBeNull();
    expect(screen.queryByRole("button", { name: "结束并整理" })).toBeNull();
  });

  it("collapses technical subsystem states into one actionable capture-health summary", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphoneController()}
      />,
    );

    const summary = await screen.findByRole("button", { name: /采集健康：录音待恢复；AI 较慢/ });
    expect(summary).toHaveTextContent("录音待恢复AI 较慢");
    expect(screen.getByLabelText("会议运行状态").querySelectorAll(".capture-health-summary")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "打开运行诊断" })).toBeNull();

    await user.click(summary);
    expect(screen.getByRole("dialog", { name: "会议连接详情" })).toBeVisible();
  });

  it("returns to the transcript when the selected assistant is collapsed and lets it reopen", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);
    await screen.findByRole("heading", { level: 1, name: "支付服务发布评审" });
    const views = within(screen.getByRole("group", { name: "会中视图" }));
    await user.click(views.getByRole("button", { name: "实时副驾" }));
    await user.click(screen.getByRole("button", { name: "收起实时副驾面板" }));
    expect(views.getByRole("button", { name: "会议文字" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("会议文字视图")).toHaveClass("is-selected");
    await user.click(screen.getByRole("link", { name: "跳到实时副驾" }));
    expect(screen.getByLabelText("实时副驾视图")).toHaveClass("is-selected");
    expect(screen.queryByRole("button", { name: "展开实时副驾面板" })).not.toBeInTheDocument();
    await user.click(views.getByRole("button", { name: "会议文字" }));
  });

  it("warns after ten seconds of fluctuating weak input and clears the warning when speech resumes", async () => {
    vi.useFakeTimers();
    try {
      const { api, transport } = dependencies();
      const mic = microphoneController({ phase: "recording", asrReady: true });
      const atLevel = (inputLevel: number) => (
        <LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport}
          microphoneController={{ ...mic, state: { ...mic.state, inputLevel } }} />
      );
      const view = render(atLevel(0.004));
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(screen.getByRole("meter", { name: "输入音量" })).toHaveAttribute("aria-valuetext", "当前较安静");
      for (let step = 0; step < 20; step++) {
        view.rerender(atLevel(step % 2 === 0 ? 0.007 : 0.004));
        expect(screen.queryByText(/声音持续偏弱/)).not.toBeInTheDocument();
        await act(async () => { await vi.advanceTimersByTimeAsync(500); });
      }
      expect(screen.getByText(/声音持续偏弱/)).toBeVisible();
      view.rerender(atLevel(0.1));
      expect(screen.getByRole("meter", { name: "输入音量" })).toHaveAttribute("aria-valuetext", "检测到声音");
      expect(screen.queryByText(/声音持续偏弱/)).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("switches the narrow-screen meeting view without unmounting transcript or coach state", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    await screen.findByRole("heading", { level: 1, name: "支付服务发布评审" });
    const switcher = screen.getByRole("group", { name: "会中视图" });
    const transcriptButton = within(switcher).getByRole("button", { name: "会议文字" });
    const coachButton = within(switcher).getByRole("button", { name: "实时副驾" });
    const transcriptPanel = screen.getByLabelText("会议文字视图");
    const coachPanel = screen.getByLabelText("实时副驾视图");

    expect(transcriptButton).toHaveAttribute("aria-pressed", "true");
    expect(transcriptPanel).toHaveClass("is-selected");
    expect(coachPanel).not.toHaveClass("is-selected");

    await user.click(screen.getByRole("link", { name: "跳到实时副驾" }));
    await waitFor(() => expect(coachPanel).toHaveFocus());
    expect(coachPanel).toHaveClass("is-selected");

    await user.click(screen.getByRole("link", { name: "跳到会议文字" }));
    await waitFor(() => expect(transcriptPanel).toHaveFocus());
    expect(transcriptPanel).toHaveClass("is-selected");

    await user.click(coachButton);
    expect(coachButton).toHaveAttribute("aria-pressed", "true");
    expect(coachPanel).toHaveClass("is-selected");
    expect(transcriptPanel).not.toHaveClass("is-selected");
    expect(screen.getByText("支付服务周五上线，但是负责人还没确定。")).toBeInTheDocument();

    expect(window.history.state).toMatchObject({ meetingPanel: "coach", meetingPanelMeetingId: "meeting-1" });
    window.history.replaceState({ meetingPanel: "transcript", meetingPanelMeetingId: "meeting-1" }, "", window.location.href);
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(transcriptButton).toHaveAttribute("aria-pressed", "true"));
    expect(transcriptPanel).toHaveClass("is-selected");
  });

  it("loads, renames, and refreshes a stable speaker through the shared live transcript", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const attributedSnapshot = {
      ...realSnapshot(),
      segments: realSnapshot().segments.map((segment) => ({
        ...segment,
        speakerId: "cluster-a",
        speakerLabel: "Speaker 1",
        labelSource: "auto" as const,
        labelLocked: false,
        speakerConfidence: 0.91,
      })),
    };
    vi.mocked(api.getSnapshot).mockResolvedValue(attributedSnapshot);
    vi.mocked(api.getTranscript).mockResolvedValue(attributedSnapshot.segments);
    vi.mocked(api.getSpeakers)
      .mockResolvedValueOnce([{
        meetingId: "meeting-1",
        speakerId: "cluster-a",
        speakerLabel: "Speaker 1",
        labelSource: "auto" as const,
        labelLocked: false,
        ordinal: 1,
        createdAtMs: 1_000,
        updatedAtMs: 1_000,
      }])
      .mockResolvedValue([{
        meetingId: "meeting-1",
        speakerId: "cluster-a",
        speakerLabel: "张工",
        labelSource: "user" as const,
        labelLocked: true,
        ordinal: 1,
        createdAtMs: 1_000,
        updatedAtMs: 2_000,
      }]);

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    await user.click(await screen.findByRole("checkbox", { name: "实验说话人" }));
    await user.click(screen.getByRole("button", { name: "Speaker 1" }));
    const input = screen.getByRole("textbox", { name: "重命名 Speaker 1" });
    await user.clear(input);
    await user.type(input, "张工");
    await user.click(screen.getByRole("button", { name: "保存 Speaker 1 的名称" }));

    await waitFor(() => expect(api.renameSpeaker).toHaveBeenCalledWith("meeting-1", "cluster-a", "张工"));
    expect(await screen.findByRole("button", { name: "张工" })).toBeVisible();
    expect(api.getSpeakers).toHaveBeenCalledWith("meeting-1", expect.any(AbortSignal));
    await waitFor(() => expect(api.getSpeakers).toHaveBeenCalledTimes(2));
  });

  it("exposes recording import from the meeting list and opens the imported review", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const onOpenMeeting = vi.fn();
    render(
      <LiveMeetingWorkbench
        meetingId={null}
        api={api}
        transport={transport}
        onOpenMeeting={onOpenMeeting}
      />,
    );

    await user.click(screen.getByRole("button", { name: "导入录音" }));
    expect(await screen.findByRole("dialog", { name: "导入录音" })).toHaveTextContent("WAV、MP3、M4A、AAC、FLAC、MP4、MOV");
    const input = screen.getByLabelText("选择要导入的录音文件") as HTMLInputElement;
    const file = new File(["audio"], "review.wav", { type: "audio/wav" });
    await user.upload(input, file);
    await user.click(screen.getByRole("button", { name: "开始导入" }));

    await waitFor(() => expect(api.importRecording).toHaveBeenCalledWith(file, "review"));
    await waitFor(() => expect(onOpenMeeting).toHaveBeenCalledWith("imported-meeting"));
  });

  it("shows an import failure on the meeting list instead of hiding it in a toast", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    vi.mocked(api.importRecording).mockRejectedValue(new Error("本地转写不可用"));
    render(<LiveMeetingWorkbench meetingId={null} api={api} transport={transport} />);

    await user.click(screen.getByRole("button", { name: "导入录音" }));
    const input = screen.getByLabelText("选择要导入的录音文件") as HTMLInputElement;
    await user.upload(input, new File(["audio"], "broken.wav", { type: "audio/wav" }));
    await user.click(screen.getByRole("button", { name: "开始导入" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("本地转写不可用");
  });

  it("rejects an empty import before making a network request", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    render(<LiveMeetingWorkbench meetingId={null} api={api} transport={transport} />);

    await user.click(screen.getByRole("button", { name: "导入录音" }));
    const input = screen.getByLabelText("选择要导入的录音文件") as HTMLInputElement;
    await user.upload(input, new File([], "empty.wav", { type: "audio/wav" }));

    expect(screen.getByRole("alert")).toHaveTextContent("录音文件为空");
    expect(api.importRecording).not.toHaveBeenCalled();
  });

  it("starts a separate meeting without resuming, ending or deleting the recoverable one", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const capture = microphoneController();
    const resume = vi.fn();
    const open = vi.fn();
    beginAttempt(["create", meetingStore(api), undefined, "microphone"], () => "old");
    render(<LiveMeetingWorkbench meetingId={null} api={api} transport={transport} microphoneController={capture}
      activeMeeting={{ meetingId: "old", state: "recoverable", elapsedMs: null }}
      onCreateMeeting={() => "new"} onOpenMeeting={open} onOpenActiveMeeting={resume} />);

    expect(screen.getByRole("button", { name: "恢复未结束会议" })).toBeEnabled();
    await confirmMeetingPreflight(user, "开始新会议");
    await waitFor(() => expect(capture.start).toHaveBeenCalledWith("new", expect.any(Object)));
    expect(api.createMeeting).toHaveBeenCalledWith("new", null, "microphone");
    expect(api.saveMeetingPreparation).toHaveBeenCalledWith("new", expect.any(Object));
    expect(open).toHaveBeenCalledWith("new");
    expect(resume).not.toHaveBeenCalled();
    expect(api.endMeeting).not.toHaveBeenCalled();
    expect(api.deleteMeeting).not.toHaveBeenCalled();
  });

  it("does not start over a new capture detected between home polls", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const capture = microphoneController();
    const old = { meetingId: "old", state: "recoverable" as const, elapsedMs: null };
    api.listMeetingsPage = vi.fn().mockImplementation(async (query) => ({
      meetings: query.status === "live" ? [{
        meetingId: "other", phase: "live", capture: { state: "active", leaseUntilMs: Date.now() + 30_000 },
      }] : [],
      hasMore: false, nextCursor: null,
    }));
    render(<LiveMeetingWorkbench meetingId={null} api={api} transport={transport} microphoneController={capture}
      activeMeeting={old} onCreateMeeting={() => "new"} />);
    await confirmMeetingPreflight(user, "开始新会议");
    expect(await screen.findByText(/另一窗口正在录音/)).toBeVisible();
    expect(api.createMeeting).not.toHaveBeenCalled();
    expect(capture.start).not.toHaveBeenCalled();
  });

  it("keeps quick start separate from recovery and rechecks capture during preflight", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const resume = vi.fn();
    const props = { api, transport, meetingId: null, onOpenActiveMeeting: resume, onCreateMeeting: () => "new" };
    const old = { meetingId: "old", state: "recoverable" as const, elapsedMs: null };
    const view = render(<LiveMeetingWorkbench {...props} activeMeeting={old} />);
    await user.click(screen.getByRole("button", { name: "恢复未结束会议" }));
    expect(resume).toHaveBeenCalledOnce();
    const toggle = screen.getByRole("button", { name: /3 步快速上手/ });
    if (toggle.getAttribute("aria-expanded") === "false") await user.click(toggle);
    await user.click(screen.getByRole("button", { name: /开始首场会议/ }));
    expect(resume).toHaveBeenCalledOnce();
    const dialog = await screen.findByRole("dialog", { name: "准备开始会议" });
    await within(dialog).findByText("本地中文实时识别可用");
    await completeDialogMicrophoneCheck(dialog);
    await user.click(within(dialog).getByLabelText("我已告知参会者并确认可以录音"));
    view.rerender(<LiveMeetingWorkbench {...props} activeMeeting={{ ...old, state: "external" }} />);
    await user.click(within(dialog).getByRole("button", { name: "开始会议" }));
    expect(await within(dialog).findByText(/另一窗口正在录音/)).toBeVisible();
    expect(api.createMeeting).not.toHaveBeenCalled();
  });

  it.each(["capturing", "paused", "reconnecting", "external"] as const)(
    "protects %s capture until the old meeting becomes recoverable", (state) => {
      const props = { ...dependencies(), meetingId: null, onOpenActiveMeeting: vi.fn() };
      const old = { meetingId: "old", state, elapsedMs: null };
      const view = render(<LiveMeetingWorkbench {...props} activeMeeting={old} />);
      expect(screen.getByRole("button", { name: "开始新会议" })).toBeDisabled();
      view.rerender(<LiveMeetingWorkbench {...props} activeMeeting={{ ...old, state: "recoverable" }} />);
      expect(screen.getByRole("button", { name: "开始新会议" })).toBeEnabled();
    },
  );

  it("lets the user view the meeting recording in another window", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const onOpenActiveMeeting = vi.fn();
    render(
      <LiveMeetingWorkbench
        meetingId={null}
        api={api}
        transport={transport}
        activeMeeting={{ meetingId: "meeting-external", state: "external", elapsedMs: null }}
        onOpenActiveMeeting={onOpenActiveMeeting}
      />,
    );

    expect(screen.queryByRole("button", { name: "开始会议" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "查看录音中的会议" }));
    expect(onOpenActiveMeeting).toHaveBeenCalledOnce();
    expect(screen.queryByRole("dialog", { name: "准备开始会议" })).not.toBeInTheDocument();
  });

  it("creates a meeting and starts the real microphone from the empty state", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const microphone = microphoneController();
    const order: string[] = [];
    const onCreateMeeting = vi.fn(() => "rec_new_meeting");
    const onOpenMeeting = vi.fn(() => order.push("meeting-opened"));
    vi.mocked(api.createMeeting).mockImplementation(async () => {
      order.push("meeting-created");
    });
    vi.mocked(api.saveMeetingPreparation).mockImplementation(async () => {
      order.push("preparation-saved");
    });
    vi.mocked(microphone.start).mockImplementation(async () => {
      order.push("microphone-started");
    });

    render(
      <LiveMeetingWorkbench
        meetingId={null}
        api={api}
        transport={transport}
        microphoneController={microphone}
        onCreateMeeting={onCreateMeeting}
        onOpenMeeting={onOpenMeeting}
      />,
    );

    await confirmMeetingPreflight(user);

    await waitFor(() => expect(microphone.start).toHaveBeenCalled());
    expect(onCreateMeeting).toHaveBeenCalledOnce();
    expect(api.createMeeting).toHaveBeenCalledWith("rec_new_meeting", null, "microphone");
    expect(api.saveMeetingPreparation).toHaveBeenCalledWith(
      "rec_new_meeting",
      expect.objectContaining({
        inputDeviceId: "mic-1",
        noticeAcknowledged: true,
        liveAnalysisProfile: "participation",
      }),
    );
    expect(microphone.start).toHaveBeenCalledWith("rec_new_meeting", {
      inputDeviceId: "mic-1",
      inputSource: "microphone",
    });
    expect(onOpenMeeting).toHaveBeenCalledWith("rec_new_meeting");
    expect(order).toEqual(["meeting-created", "preparation-saved", "meeting-opened", "microphone-started"]);
  });

  it("does not repeat preflight on the live route while the granted pair is connecting", async () => {
    const { api, transport } = dependencies();
    const microphone = microphoneController();
    let ready!: () => void;
    const connecting = new Promise<void>((resolve) => { ready = resolve; });
    const grant = { getTracks: () => [], getAudioTracks: () => [{ readyState: "live" }], getVideoTracks: () => [] };
    Object.assign(navigator.mediaDevices, { getDisplayMedia: vi.fn().mockResolvedValue(grant) });
    vi.mocked(microphone.start).mockImplementation(async (_, options) => {
      expect(options?.webCapture?.take().display).toBe(grant);
      await connecting;
    });
    const props = { api, transport, microphoneController: microphone, onCreateMeeting: () => "web_pair", onOpenMeeting: vi.fn() };
    const view = render(<LiveMeetingWorkbench {...props} meetingId={null} />);
    fireEvent.click(await screen.findByRole("button", { name: "开始会议" }));
    const dialog = within(await screen.findByRole("dialog", { name: "准备开始会议" }));
    await dialog.findByText("本地中文实时识别可用");
    fireEvent.click(dialog.getByRole("button", { name: "麦克风 + 电脑声音" }));
    const consent = dialog.getByLabelText<HTMLInputElement>("我已告知参会者并确认可以录音");
    if (!consent.checked) fireEvent.click(consent);
    fireEvent.click(dialog.getByRole("button", { name: "开始会议" }));
    await waitFor(() => expect(microphone.start).toHaveBeenCalledOnce());
    expect(api.createMeeting).toHaveBeenCalledWith("web_pair", null, "microphone");
    expect(api.saveMeetingPreparation).toHaveBeenCalledWith("web_pair", expect.objectContaining({ inputSource: "microphone" }));
    expect(vi.mocked(api.saveMeetingPreparation).mock.calls[0][1]).not.toHaveProperty("webCapture");
    view.rerender(<LiveMeetingWorkbench {...props} meetingId="web_pair" />);
    await act(async () => { ready(); await connecting; });
    const storageChecks = vi.mocked(fetch).mock.calls.filter(([url]) => String(url).endsWith("/v2/storage/preflight"));
    expect(storageChecks).toHaveLength(1);
  });

  it("refreshes the saved preparation without asking users to choose a coach skill", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const microphone = microphoneController();
    let preparationSaved = false;
    const projectPreparation = {
      meetingId: "meeting-1",
      hotwords: [],
      inputSource: "microphone" as const,
      inputDeviceId: "mic-1",
      inputDeviceName: "MacBook Microphone",
      noticeAcknowledged: true,
      presetId: "project" as const,
      meetingGoal: "同步项目进度并明确下一步",
      participantRole: null,
      focusPoints: ["进展", "阻塞", "负责人", "截止时间"],
      outputFormat: "action_plan" as const,
      proactiveSuggestionPolicy: "low_frequency" as const,
      version: 1,
      updatedAtMs: 1,
    };
    api.getMeetingPreparation = vi.fn(async () => {
      if (!preparationSaved) throw new ApiError(404, "meeting preparation not found", {});
      return projectPreparation;
    });
    api.getMeetingPreparationVersions = vi.fn(async () => (
      preparationSaved ? [projectPreparation] : []
    ));
    vi.mocked(api.saveMeetingPreparation).mockImplementation(async () => {
      preparationSaved = true;
    });

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphone}
      />,
    );

    expect(await screen.findByText("通用对话")).toBeVisible();
    await waitFor(() => expect(api.getMeetingPreparation).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("button", { name: "恢复录音" }));
    const dialog = await screen.findByRole("dialog", { name: "准备开始会议" });
    await within(dialog).findByText("本地中文实时识别可用");
    await completeDialogMicrophoneCheck(dialog);
    expect(within(dialog).queryByRole("combobox", { name: /^教练技能包/ })).not.toBeInTheDocument();
    await user.click(within(dialog).getByLabelText("我已告知参会者并确认可以录音"));
    await user.click(within(dialog).getByRole("button", { name: "开始会议" }));

    await waitFor(() => expect(api.saveMeetingPreparation).toHaveBeenCalledWith(
      "meeting-1",
      expect.objectContaining({ noticeAcknowledged: true, hotwords: [] }),
    ));
    expect(await screen.findByText("项目执行")).toBeVisible();
    expect(api.getMeetingPreparation).toHaveBeenCalledTimes(3);
  });

  it("passes the packaged system-audio selection to the single capture owner", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const capture = microphoneController();
    const invokeMock = vi.fn(async (command: string, args?: Record<string, unknown>) => {
      void args;
      if (command === "system_audio_adapter_prepare") {
        return {
          command_status: "ok",
          status: "not_started",
          source: "system_audio",
          helper_present: true,
          captures_audio: false,
          fallback_source: null,
          errors: [],
        };
      }
      throw new Error(`unexpected command: ${command}`);
    });
    window.__TAURI__ = {
      core: {
        invoke: <T,>(command: string, args?: Record<string, unknown>) => (
          invokeMock(command, args) as Promise<T>
        ),
      },
    };

    render(
      <LiveMeetingWorkbench
        meetingId={null}
        api={api}
        transport={transport}
        microphoneController={capture}
        onCreateMeeting={() => "rec_system_audio"}
      />,
    );

    await user.click(screen.getByRole("button", { name: "开始会议" }));
    const dialog = await screen.findByRole("dialog", { name: "准备开始会议" });
    await within(dialog).findByText("本地中文实时识别可用");
    await user.click(within(dialog).getByRole("radio", { name: "系统音频" }));
    await waitFor(() => expect(within(dialog).getByRole("radio", { name: "系统音频" }))
      .toHaveAttribute("aria-checked", "true"));
    await user.click(within(dialog).getByLabelText("我已告知参会者并确认可以录音"));
    await user.click(within(dialog).getByRole("button", { name: "开始会议" }));

    await waitFor(() => expect(capture.start).toHaveBeenCalledWith("rec_system_audio", {
      inputDeviceId: null,
      inputSource: "system_audio",
    }));
    expect(api.saveMeetingPreparation).toHaveBeenCalledWith(
      "rec_system_audio",
      expect.objectContaining({ inputSource: "system_audio", inputDeviceName: "系统音频" }),
    );
    expect(invokeMock.mock.calls.some(([command]) => String(command).startsWith("mic_adapter_"))).toBe(false);
  });

  it("creates a two-track meeting intent and starts the dual-track capture owner once", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const capture = microphoneController();
    const invokeMock = vi.fn(async (command: string, args?: Record<string, unknown>) => {
      void args;
      if (command === "dual_track_adapter_status") {
        return {
          command_status: "ok",
          status: "not_recording",
          requested_mode: "dual_track",
          active_mode: "none",
          active_track_count: 0,
          microphone: { command_status: "ok", status: "not_started", helper_present: true, captures_audio: false, errors: [] },
          system_audio: { command_status: "ok", status: "not_started", helper_present: true, captures_audio: false, fallback_source: null, errors: [] },
        };
      }
      throw new Error(`unexpected command: ${command}`);
    });
    window.__TAURI__ = {
      core: {
        invoke: <T,>(command: string, args?: Record<string, unknown>) => (
          invokeMock(command, args) as Promise<T>
        ),
      },
    };

    render(
      <LiveMeetingWorkbench
        meetingId={null}
        api={api}
        transport={transport}
        microphoneController={capture}
        onCreateMeeting={() => "rec_dual_track"}
      />,
    );

    await user.click(screen.getByRole("button", { name: "开始会议" }));
    const dialog = await screen.findByRole("dialog", { name: "准备开始会议" });
    const dualTrack = await within(dialog).findByRole("radio", { name: "双轨" });
    await user.click(dualTrack);
    await user.click(within(dialog).getByLabelText("我已告知参会者并确认可以录音"));
    await user.click(within(dialog).getByRole("button", { name: "开始会议" }));

    await waitFor(() => expect(api.createMeeting).toHaveBeenCalledWith(
      "rec_dual_track",
      null,
      "dual_track",
    ));
    expect(api.saveMeetingPreparation).toHaveBeenCalledWith(
      "rec_dual_track",
      expect.objectContaining({
        inputSource: "dual_track",
        inputDeviceId: null,
        inputDeviceName: "麦克风 + 系统音频",
      }),
    );
    expect(capture.start).toHaveBeenCalledOnce();
    expect(capture.start).toHaveBeenCalledWith("rec_dual_track", {
      inputDeviceId: null,
      inputSource: "dual_track",
    });
  });

  it("returns to the meeting list when creating a new meeting fails", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const onBackToMeetings = vi.fn();
    vi.mocked(api.createMeeting).mockRejectedValue(new Error("会议存储不可用"));
    render(
      <LiveMeetingWorkbench
        meetingId={null}
        api={api}
        transport={transport}
        onCreateMeeting={() => "failed-meeting"}
        onBackToMeetings={onBackToMeetings}
      />,
    );

    await confirmMeetingPreflight(user);

    await waitFor(() => expect(onBackToMeetings).toHaveBeenCalledOnce());
  });

  it("rolls back a newly created meeting when microphone startup fails", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const microphone = microphoneController();
    const onBackToMeetings = vi.fn();
    vi.mocked(microphone.start).mockRejectedValue(new Error("麦克风权限请求超时"));

    render(
      <LiveMeetingWorkbench
        meetingId={null}
        api={api}
        transport={transport}
        microphoneController={microphone}
        onCreateMeeting={() => "rec_mic_timeout"}
        onBackToMeetings={onBackToMeetings}
      />,
    );

    await confirmMeetingPreflight(user);

    await waitFor(() => {
      expect(api.deleteMeeting).toHaveBeenCalledWith("rec_mic_timeout");
      expect(onBackToMeetings).toHaveBeenCalledOnce();
    });
    expect(screen.getByRole("alert")).toHaveTextContent("麦克风权限请求超时");
  });

  it("preserves bound pre-meeting materials and retries capture in the same meeting", async () => {
    const user = userEvent.setup(); const { api, transport } = dependencies(); const capture = microphoneController();
    const materials = preparedMaterials(); const createId = vi.fn().mockReturnValueOnce("rec_materials").mockReturnValue("must-not-be-used"); const opened = vi.fn();
    vi.mocked(capture.start).mockRejectedValueOnce(new Error("声音输入暂时不可用")).mockResolvedValue(undefined);
    sessionStorage.setItem("talktrace-material-draft", "prepared-set");
    render(<LiveMeetingWorkbench meetingId={null} api={api} materialsApi={materials} transport={transport} microphoneController={capture} onCreateMeeting={createId} onOpenMeeting={opened} />);
    await confirmMeetingPreflight(user);
    await screen.findByText(/资料已保留，请重试同一会议/);
    expect(api.createMeeting).toHaveBeenCalledWith("rec_materials", null, "microphone", undefined, { materialSetId: "prepared-set", expectedMaterialSetRevision: 4, idempotencyKey: expect.any(String) });
    expect(api.deleteMeeting).not.toHaveBeenCalled();
    expect(opened).toHaveBeenCalledWith("rec_materials");
    const dialog = screen.getByRole("dialog", { name: "准备开始会议" });
    await completeDialogMicrophoneCheck(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: "开始会议" }));
    await waitFor(() => expect(capture.start).toHaveBeenCalledTimes(2));
    expect(vi.mocked(capture.start).mock.calls.map((call) => call[0])).toEqual(["rec_materials", "rec_materials"]);
    expect(api.createMeeting).toHaveBeenCalledTimes(1); expect(createId).toHaveBeenCalledTimes(1);
    sessionStorage.removeItem("talktrace-material-draft");
  });
  it("replays a lost create receipt after remount with the exact same meeting and idempotency key", async () => {
    const user = userEvent.setup(); const { api, transport } = dependencies(); const capture = microphoneController(); const materials = preparedMaterials();
    vi.mocked(api.createMeeting).mockRejectedValueOnce(new Error("网络响应未确认")).mockResolvedValue(undefined);
    sessionStorage.setItem("talktrace-material-draft", "prepared-set");
    const first = render(<LiveMeetingWorkbench meetingId={null} api={api} materialsApi={materials} transport={transport} microphoneController={capture} onCreateMeeting={() => "rec_receipt"} />);
    await confirmMeetingPreflight(user);
    await screen.findByText(/资料仍在本地/);
    const original = vi.mocked(api.createMeeting).mock.calls[0];
    expect(sessionStorage.getItem(MATERIAL_START_KEY)).toContain("rec_receipt"); first.unmount();
    const newId = vi.fn(() => "must-not-create-new-meeting");
    render(<LiveMeetingWorkbench meetingId={null} api={api} materialsApi={materials} transport={transport} microphoneController={capture} onCreateMeeting={newId} />);
    await screen.findByText(/上次会议准备已恢复/);
    expect(api.createMeeting).toHaveBeenCalledTimes(1); expect(capture.start).not.toHaveBeenCalled();
    await confirmMeetingPreflight(user);
    await waitFor(() => expect(capture.start).toHaveBeenCalledWith("rec_receipt", expect.any(Object)));
    expect(vi.mocked(api.createMeeting).mock.calls[1]).toEqual(original);
    expect(newId).not.toHaveBeenCalled(); expect(sessionStorage.getItem(MATERIAL_START_KEY)).toBeNull();
    sessionStorage.removeItem("talktrace-material-draft");
  });
  it("only reads an already-bound restored meeting and waits for an explicit start before capture", async () => {
    const { api, transport } = dependencies(); const capture = microphoneController(); const materials = preparedMaterials(); const opened = vi.fn();
    sessionStorage.setItem(MATERIAL_START_KEY, JSON.stringify({ meetingId: "rec_bound", setId: "prepared-set", setRevision: 4, key: "original-key", created: false, title: null, inputSource: "microphone" }));
    vi.mocked(materials.get).mockResolvedValue({ material_set: { id: "prepared-set", state: "bound", meeting_id: "rec_bound", revision: 5, context_revision: 2 }, attachments: [] });
    render(<LiveMeetingWorkbench meetingId={null} api={api} materialsApi={materials} transport={transport} microphoneController={capture} onOpenMeeting={opened} onCreateMeeting={() => "wrong-meeting"} />);
    await screen.findByText(/上次会议准备已恢复/);
    expect(api.createMeeting).not.toHaveBeenCalled(); expect(materials.forMeeting).not.toHaveBeenCalled(); expect(capture.start).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "只查看原会议" }));
    expect(opened).toHaveBeenCalledWith("rec_bound"); expect(capture.start).not.toHaveBeenCalled();
    sessionStorage.removeItem(MATERIAL_START_KEY);
  });
  it("blocks a mismatched restored scope rather than inventing a new meeting", async () => {
    const { api, transport } = dependencies(); const capture = microphoneController(); const materials = preparedMaterials(); const newId = vi.fn(); const opened = vi.fn();
    sessionStorage.setItem(MATERIAL_START_KEY, JSON.stringify({ meetingId: "rec_original", setId: "prepared-set", setRevision: 4, key: "original-key", created: false, title: null, inputSource: "microphone" }));
    vi.mocked(materials.get).mockResolvedValue({ material_set: { id: "prepared-set", state: "bound", meeting_id: "other-meeting", revision: 5, context_revision: 2 }, attachments: [] });
    render(<LiveMeetingWorkbench meetingId={null} api={api} materialsApi={materials} transport={transport} microphoneController={capture} onCreateMeeting={newId} onOpenMeeting={opened} />);
    await screen.findByText(/上次资料已删除或属于其他会议/);
    expect(screen.getByRole("button", { name: "开始会议" })).toBeDisabled();
    expect(newId).not.toHaveBeenCalled(); expect(api.createMeeting).not.toHaveBeenCalled(); expect(capture.start).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "只查看原会议" })); expect(opened).toHaveBeenCalledWith("rec_original");
    sessionStorage.removeItem(MATERIAL_START_KEY);
  });

  it("keeps capture controls hidden until the initial meeting snapshot arrives", async () => {
    const { api, transport } = dependencies();
    let resolveSnapshot: ((snapshot: MeetingSnapshot) => void) | undefined;
    vi.mocked(api.getSnapshot).mockImplementation(
      () => new Promise((resolve) => {
        resolveSnapshot = resolve;
      }),
    );
    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphoneController({ phase: "recording" })}
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent("正在加载会议状态");
    expect(screen.queryByRole("button", { name: "开始录音" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "暂停录音" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "结束并整理" })).not.toBeInTheDocument();

    resolveSnapshot?.(realSnapshot());
    expect(await screen.findByText("支付服务周五上线，但是负责人还没确定。")).toBeVisible();
  });

  it("shows the complete live projection and exactly one end-meeting command", async () => {
    const { api, transport } = dependencies();
    const onBackToMeetings = vi.fn();
    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        onBackToMeetings={onBackToMeetings}
      />,
    );

    expect(await screen.findByText("支付服务周五上线，但是负责人还没确定。")).toBeVisible();
    expect(screen.getByText("回滚窗口我们还需要再确认")).toBeVisible();
    expect(screen.queryByText("支付服务上线安排")).not.toBeInTheDocument();
    expect(screen.getByText("谁负责本次上线，并在什么条件下执行回滚？")).toBeVisible();
    expect(screen.queryByText("上线负责人是谁？")).not.toBeInTheDocument();
    expect(screen.getByText("已校对")).toBeVisible();
    expect(screen.getByRole("button", { name: "返回会议列表" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "结束并整理" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "直接结束并整理" })).toBeVisible();
  });

  it("does not render a microphone partial after its segment is committed", async () => {
    const { api, transport } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      activePartial: {
        segmentId: "segment-1",
        text: "同一段 final 的暂存副本",
        startedAtMs: 2_000,
        updatedAtMs: 8_100,
      },
    });

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    await screen.findByText("支付服务周五上线，但是负责人还没确定。");
    expect(screen.queryByText("同一段 final 的暂存副本")).not.toBeInTheDocument();
  });

  it("does not label deterministic text normalization as an AI correction", async () => {
    const { api, transport } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      segments: realSnapshot().segments.map((segment) => ({
        ...segment,
        revision: 1,
      })),
    });

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    expect(await screen.findByText("支付服务周五上线，但是负责人还没确定。")).toBeVisible();
    expect(screen.queryByText("已校对")).not.toBeInTheDocument();
  });

  it("uses correction status instead of semantic paragraph revision for AI labels", async () => {
    const { api, transport } = dependencies();
    const snapshot = realSnapshot();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...snapshot,
      segments: snapshot.segments.map((segment) => ({
        ...segment,
        revision: 2,
        correctionStatus: "no_change",
      })),
      semanticParagraphs: [{
        meetingId: "meeting-1",
        paragraphId: "paragraph-1",
        revision: 3,
        text: snapshot.segments[0].normalizedText,
        startMs: 2_000,
        endMs: 6_000,
        status: "active",
        checkpointIds: ["segment-1"],
        createdAtMs: 6_100,
        updatedAtMs: 7_000,
      }],
    });

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    const mark = await screen.findByText("已校对");
    expect(mark).toHaveAttribute("title", "校对未改字");
    expect(screen.queryByText("查看识别原文")).not.toBeInTheDocument();
  });

  it("shows one compact corrected paragraph without repeating the raw recognition", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const snapshot = realSnapshot();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...snapshot,
      segments: snapshot.segments.map((segment) => ({
        ...segment,
        correctionStatus: "changed",
        correctionBeforeText: segment.text,
        correctionAfterText: segment.normalizedText,
      })),
    });

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    await user.click(await screen.findByText("查看识别原文"));
    const details = screen.getByText("查看识别原文").closest("details");
    expect(details).not.toBeNull();
    if (details) {
      expect(details.parentElement).toHaveClass("segment-content");
      expect(within(details).getByText("识别原文（正文已展示校对稿）")).toBeVisible();
      expect(within(details).getByText("支付服务周五上线但是负责人还没定")).toBeVisible();
      expect(within(details).queryByText("支付服务周五上线，但是负责人还没确定。")).not.toBeInTheDocument();
    }
  });

  it("keeps internal runtime terminology inside the diagnostics drawer", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);
    await screen.findByText("支付服务周五上线，但是负责人还没确定。");

    expect(screen.queryByText("provider_mode")).not.toBeInTheDocument();
    expect(screen.queryByText("acceptance_gate")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /采集健康：/ }));
    const drawer = screen.getByRole("dialog", { name: "会议连接详情" });
    await user.click(within(drawer).getByText("技术详情"));
    expect(within(drawer).getByText(/provider_mode/)).toBeVisible();
    expect(within(drawer).getByText(/acceptance_gate/)).toBeVisible();
  });

  it("re-reads diagnostics without creating, uploading, saving, exporting, or invoking AI work", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);
    await screen.findByText("支付服务周五上线，但是负责人还没确定。");
    const readsBefore = vi.mocked(api.getSnapshot).mock.calls.length;

    await user.click(screen.getByRole("button", { name: /采集健康：/ }));
    const drawer = screen.getByRole("dialog", { name: "会议连接详情" });
    await user.click(within(drawer).getByRole("button", { name: "重新读取状态" }));

    await waitFor(() => expect(api.getSnapshot).toHaveBeenCalledTimes(readsBefore + 1));
    expect(api.createMeeting).not.toHaveBeenCalled();
    expect(api.saveMeetingPreparation).not.toHaveBeenCalled();
    expect(api.importRecording).not.toHaveBeenCalled();
    expect(api.retryImportJob).not.toHaveBeenCalled();
    expect(api.updateMeetingTitle).not.toHaveBeenCalled();
    expect(api.deleteMeeting).not.toHaveBeenCalled();
    expect(api.exportMeeting).not.toHaveBeenCalled();
    expect(api.exportDiagnosticBundle).not.toHaveBeenCalled();
    expect(api.saveReviewDocument).not.toHaveBeenCalled();
    expect(api.regenerateDocument).not.toHaveBeenCalled();
    expect(api.retryReviewJob).not.toHaveBeenCalled();
    expect(api.endMeeting).not.toHaveBeenCalled();
    expect(api.saveSuggestionFeedback).not.toHaveBeenCalled();
    expect(api.saveFactStatus).not.toHaveBeenCalled();
    expect(api.markUiRendered).not.toHaveBeenCalled();
  });

  it("exports one redacted runtime bundle from the diagnostics drawer", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);
    await screen.findByText("支付服务周五上线，但是负责人还没确定。");

    await user.click(screen.getByRole("button", { name: /采集健康：/ }));
    const drawer = screen.getByRole("dialog", { name: "会议连接详情" });
    await user.click(within(drawer).getByRole("button", { name: "导出脱敏诊断包" }));

    await waitFor(() => expect(api.exportDiagnosticBundle).toHaveBeenCalledOnce());
    expect(api.createMeeting).not.toHaveBeenCalled();
    expect(api.importRecording).not.toHaveBeenCalled();
    expect(api.exportMeeting).not.toHaveBeenCalled();
    expect(api.endMeeting).not.toHaveBeenCalled();
  });

  it("saves suggestion feedback only after the typed command succeeds", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);
    await screen.findByText("谁负责本次上线，并在什么条件下执行回滚？");

    await user.click(screen.getByRole("button", { name: "保留建议" }));
    await waitFor(() =>
      expect(api.saveSuggestionFeedback).toHaveBeenCalledWith("meeting-1", "suggestion-1", "kept"),
    );
    expect(await screen.findByRole("status", { name: "操作反馈" })).toHaveTextContent("建议已保留");
  });

  it("reports a committed suggestion after render and ignores receipt failure", async () => {
    const { api } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      lastSeq: 0,
      suggestions: [],
    });
    vi.mocked(api.markUiRendered).mockRejectedValue(new Error("trace unavailable"));
    const committedEvent = {
      meetingId: "meeting-1",
      seq: 1,
      eventId: "event-1",
      type: "suggestion.committed",
      aggregateType: "suggestion",
      aggregateId: "suggestion-2",
      occurredAtMs: 9_000,
      correlationId: "generation-2",
      causationId: "job-2",
      idempotencyKey: "suggestion.committed:suggestion-2:4",
      payload: {
        suggestion_id: "suggestion-2",
        meeting_id: "meeting-1",
        job_id: "job-2",
        generation_id: "generation-2",
        evidence_segment_id: "segment-1",
        evidence_transcript_seq: 1,
        evidence_hash: "hash-1",
        state_revision: 1,
        status: "committed",
        draft_text: "请确认回滚窗口",
        draft_seq: 4,
        text: "回滚窗口和触发条件是否已经确认？",
        final_draft_seq: 4,
        created_at_ms: 8_000,
        updated_at_ms: 9_000,
        committed_at_ms: 9_000,
        source: "llm_first",
        llm_called: true,
        batch_id: "batch-2",
        provider: "openai_compatible_gateway",
        model: "fixture-model",
        evidence: {
          segment_ids: ["segment-1"],
          quote: "请确认回滚窗口",
          evidence_hash: "hash-1",
          state_revision: 1,
        },
      },
      publishedAtMs: null,
    };
    const transport: MeetingEventTransport = {
      kind: "sse",
      subscribe(subscription) {
        subscription.onConnection("live");
        subscription.onEvents([committedEvent]);
        return () => undefined;
      },
    };

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    expect(await screen.findByText("回滚窗口和触发条件是否已经确认？")).toBeVisible();
    await waitFor(() => expect(api.markUiRendered).toHaveBeenCalledWith("job-2", 1, 4));
    expect(screen.getByText("回滚窗口和触发条件是否已经确认？")).toBeVisible();
    expect(screen.queryByText("trace unavailable")).not.toBeInTheDocument();
  });

  it.each(["snapshot", "event"] as const)("acknowledges a newly marked automatic participation publication once through real HttpMeetingApi with %s delivery and no Fast answer", async (delivery) => {
    const { api } = dependencies();
    const capture = microphoneController();
    const previousFetch = globalThis.fetch;
    const jobId = "synthetic-auto-render-job";
    const decisionId = "synthetic-auto-render-decision";
    const eventSeq = 14;
    const evidence = { segment_ids: ["segment-1"], quote: "负责人还没有确定", evidence_hash: "hash-1", state_revision: 1 };
    const provenance = { source: "llm_first", job_id: jobId, batch_id: "synthetic-auto-batch", provider: "openai_compatible_gateway", model: "fixture-model", llm_called: true, evidence };
    const decision = { origin: "pi", status: "intervention", job_id: jobId, decision_id: decisionId, run_id: "synthetic-auto-run", meeting_id: "meeting-1", prompt_profile: "participation", analysis_kind: "participation", topic_id: "synthetic-auto-topic", analysis_basis_revision: 2, trigger_type: "discussion_update", valid_until_ms: Date.now() + 60_000, lifecycle_action: "retain" };
    const receipt = { meeting_id: "meeting-1", job_id: jobId, decision_id: decisionId, event_seq: eventSeq, input_version: 2, draft_seq: 0 };
    const intervention = { ...provenance, ...decision, ui_render_receipt: receipt, say_this: "先明确负责人，再决定上线条件。", why_now: "当前上线方案缺少负责人。", evidence_segment_ids: ["segment-1"], evidence_quote: evidence.quote, event_type: "execution_gap", title: "明确上线条件", urgency: "medium", proposal_type: "professional_proposal" };
    const event = { meeting_id: "meeting-1", seq: eventSeq, event_id: "synthetic-auto-event", type: "meeting.intelligence.applied", aggregate_type: "meeting_intelligence", aggregate_id: jobId, occurred_at_ms: Date.now(), correlation_id: "meeting-1", causation_id: jobId, idempotency_key: `applied:${jobId}`, payload: { ...provenance, coach_decision: decision, coach_intervention: intervention } };
    let eventDelivered = false;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), window.location.href);
      const reply = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
      if (url.pathname.endsWith("/snapshot")) {
        const published = delivery === "snapshot" || eventDelivered;
        return reply({ meeting_id: "meeting-1", title: "合成自动建议回执核查", last_seq: published ? eventSeq : eventSeq - 1, live_analysis_profile: "participation", segments: realSnapshot().segments, suggestions: [], runtime: { phase: "live" }, ...(published ? { coach_intervention: intervention, coach_decision: decision } : {}) });
      }
      if (url.pathname.endsWith("/events")) {
        const afterSeq = Number(url.searchParams.get("after_seq"));
        const events = delivery === "event" && afterSeq < eventSeq ? [event] : [];
        if (events.length) eventDelivered = true;
        return reply({ meeting_id: "meeting-1", after_seq: afterSeq, last_seq: eventSeq, events, has_more: false, next_after_seq: eventSeq });
      }
      if (url.pathname.endsWith(`/traces/${jobId}/ui-rendered`)) return reply({});
      return previousFetch(input, init);
    });
    vi.stubGlobal("fetch", fetcher);
    const http = new HttpMeetingApi();
    api.getSnapshot = (id, signal) => http.getSnapshot(id, signal);
    api.markUiRendered = (id, seq, draftSeq, signal) => http.markUiRendered(id, seq, draftSeq, signal);
    api.markCoachUiRendered = (value, signal) => http.markCoachUiRendered(value, signal);
    const view = render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={new PollingEventTransport(http, 100_000)} microphoneController={capture} />);
    try {
      const card = await screen.findByTestId("follow-up-card");
      expect(card).toBeVisible();
      expect(card).toHaveTextContent(intervention.say_this);
      expect(card).toHaveAttribute("data-ui-render-job-id", jobId);
      expect(screen.queryByTestId("answer-card")).not.toBeInTheDocument();
      const ackCalls = () => fetcher.mock.calls.filter(([input, init]) => String(input).includes(`/traces/${jobId}/ui-rendered`) && init?.method === "POST");
      await waitFor(() => expect(ackCalls()).toHaveLength(1));
      expect(JSON.parse(String(ackCalls()[0][1]?.body))).toEqual(receipt);
      await act(async () => { await new Promise<void>((resolve) => window.requestAnimationFrame(() => resolve())); });
      expect(ackCalls()).toHaveLength(1);
      expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
      expect(capture.start).not.toHaveBeenCalled();
    } finally {
      view.unmount();
    }
  });

  it.each(["old", "old-event", "unknown-field", "fractional-version", "cross-meeting", "wrong-job", "wrong-decision", "expired", "withdrawn", "topic-changed", "basis-changed", "hidden", "ended"] as const)("does not backfill a participation DOM receipt for %s through the real HTTP client", async (scenario) => {
    const { api } = dependencies();
    const capture = microphoneController();
    const previousFetch = globalThis.fetch;
    const jobId = "synthetic-rejected-render";
    const decisionId = "synthetic-rejected-decision";
    const receipt: Record<string, unknown> = { meeting_id: "meeting-1", job_id: jobId, decision_id: decisionId, event_seq: 14, input_version: 2, draft_seq: 0 };
    if (scenario === "unknown-field") receipt.future_identity = "untrusted";
    if (scenario === "fractional-version") receipt.input_version = 1.5;
    if (scenario === "cross-meeting") receipt.meeting_id = "other-meeting";
    if (scenario === "wrong-job") receipt.job_id = "other-job";
    if (scenario === "wrong-decision") receipt.decision_id = "other-decision";
    const provenance = { source: "llm_first", job_id: jobId, batch_id: "synthetic-batch", provider: "openai_compatible_gateway", model: "fixture-model", llm_called: true, evidence: { segment_ids: ["segment-1"] } };
    const decision = { origin: "pi", status: scenario === "withdrawn" ? "stale" : "intervention", job_id: jobId, decision_id: decisionId, prompt_profile: "participation", analysis_kind: "participation", topic_id: "topic-current", analysis_basis_revision: 2, valid_until_ms: scenario === "expired" ? Date.now() - 1 : Date.now() + 60_000, lifecycle_action: scenario === "withdrawn" ? "retract" : "retain" };
    const intervention = { ...provenance, ...decision, say_this: "这条合成建议保持可核对。", why_now: "合成材料中的边界需要核对。", evidence_segment_ids: ["segment-1"], evidence_quote: "负责人尚未确定", event_type: "execution_gap", urgency: "medium", ...(scenario === "old" || scenario === "old-event" ? {} : { ui_render_receipt: receipt }) };
    if (scenario === "topic-changed") decision.topic_id = "topic-new";
    if (scenario === "basis-changed") decision.analysis_basis_revision = 3;
    let eventDelivered = false;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), window.location.href);
      const reply = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
      if (url.pathname.endsWith("/snapshot")) {
        const published = scenario !== "old-event" || eventDelivered;
        return reply({ meeting_id: "meeting-1", title: "合成回执拒绝反例", last_seq: published ? 14 : 13, live_analysis_profile: "participation", segments: realSnapshot().segments, suggestions: [], runtime: { phase: scenario === "ended" ? "ended" : "live" }, ...(published ? { coach_intervention: intervention, coach_decision: decision, coach_history: scenario === "ended" ? [{ ...intervention, history_id: "old-history", created_at_ms: 1 }] : [] } : {}) });
      }
      if (url.pathname.endsWith("/events")) {
        const afterSeq = Number(url.searchParams.get("after_seq"));
        const events = scenario === "old-event" && !eventDelivered ? [{ meeting_id: "meeting-1", seq: 14, event_id: "old-event", type: "meeting.intelligence.applied", aggregate_type: "meeting_intelligence", aggregate_id: jobId, occurred_at_ms: Date.now(), correlation_id: "meeting-1", causation_id: jobId, idempotency_key: jobId, payload: { ...provenance, coach_intervention: intervention, coach_decision: decision } }] : [];
        eventDelivered = true;
        return reply({ meeting_id: "meeting-1", after_seq: afterSeq, last_seq: 14, events, has_more: false, next_after_seq: 14 });
      }
      return previousFetch(input, init);
    });
    vi.stubGlobal("fetch", fetcher);
    const http = new HttpMeetingApi();
    api.getSnapshot = (id, signal) => http.getSnapshot(id, signal);
    api.markUiRendered = (id, seq, draftSeq, signal) => http.markUiRendered(id, seq, draftSeq, signal);
    api.markCoachUiRendered = (value, signal) => http.markCoachUiRendered(value, signal);
    const view = render(<div hidden={scenario === "hidden"}><LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={new PollingEventTransport(http, 100_000)} microphoneController={capture} /></div>);
    try {
      await screen.findByText("合成回执拒绝反例");
      if (!["expired", "withdrawn", "ended"].includes(scenario)) {
        const card = await screen.findByTestId("follow-up-card");
        expect(card).toHaveTextContent(intervention.say_this);
      }
      await act(async () => { await new Promise<void>((resolve) => window.requestAnimationFrame(() => resolve())); });
      expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
      expect(capture.start).not.toHaveBeenCalled();
    } finally { view.unmount(); }
  });

  it("acknowledges only the explicitly selected new publication while the actual-client reader holds the previous card", async () => {
    vi.useFakeTimers();
    const readerKey = "meeting-copilot-participation-reader:meeting-1:live";
    sessionStorage.removeItem(readerKey);
    const { api, transport } = dependencies();
    const capture = microphoneController();
    const previousFetch = globalThis.fetch;
    let current = 0;
    const receipt = { meeting_id: "meeting-1", job_id: "new-render-job", decision_id: "new-render-decision", event_seq: 15, input_version: 3, draft_seq: 0 };
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), window.location.href);
      const reply = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
      if (url.pathname.endsWith("/snapshot")) {
        const jobId = current ? receipt.job_id : "previous-render-job";
        const decisionId = current ? receipt.decision_id : "previous-render-decision";
        const provenance = { source: "llm_first", job_id: jobId, batch_id: "synthetic-batch", provider: "openai_compatible_gateway", model: "fixture-model", llm_called: true, evidence: { segment_ids: ["segment-1"] } };
        const decision = { origin: "pi", status: "intervention", job_id: jobId, decision_id: decisionId, topic_id: "same-topic", analysis_basis_revision: 2, valid_until_ms: Date.now() + 60_000, lifecycle_action: "retain", analysis_kind: "participation", prompt_profile: "participation" };
        const card = { ...provenance, ...decision, say_this: current ? "这是明确切换之后的新建议正文。" : "这是正在阅读的旧建议正文。", why_now: "合成讨论边界尚待核对。", evidence_segment_ids: ["segment-1"], evidence_quote: "边界待核对", event_type: "execution_gap", urgency: "medium", ...(current ? { ui_render_receipt: receipt } : {}) };
        return reply({ meeting_id: "meeting-1", title: "合成阅读锁回执", last_seq: current ? 20 : 14, live_analysis_profile: "participation", segments: realSnapshot().segments, suggestions: [], runtime: { phase: "live" }, coach_intervention: card, coach_decision: decision });
      }
      if (url.pathname.endsWith("/ui-rendered")) return reply({});
      return previousFetch(input, init);
    });
    vi.stubGlobal("fetch", fetcher);
    const http = new HttpMeetingApi();
    api.getSnapshot = (id, signal) => http.getSnapshot(id, signal);
    api.markCoachUiRendered = (value, signal) => http.markCoachUiRendered(value, signal);
    const view = render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
    try {
      await act(async () => { await vi.advanceTimersByTimeAsync(20); });
      fireEvent.mouseDown(screen.getByTestId("follow-up-card"));
      current = 1;
      await act(async () => { await vi.advanceTimersByTimeAsync(3020); });
      expect(screen.getByTestId("follow-up-card")).toHaveTextContent("这是正在阅读的旧建议正文。");
      expect(screen.getByTestId("follow-up-card")).toHaveAttribute("data-ui-render-job-id", "previous-render-job");
      expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
      fireEvent.click(screen.getByRole("button", { name: "有新建议，查看最新" }));
      await act(async () => { await vi.advanceTimersByTimeAsync(3020); });
      expect(screen.getByTestId("follow-up-card")).toHaveTextContent("这是明确切换之后的新建议正文。");
      const posts = fetcher.mock.calls.filter(([, init]) => init?.method === "POST");
      expect(posts).toHaveLength(1);
      expect(JSON.parse(String(posts[0][1]?.body))).toEqual(receipt);
      expect(capture.start).not.toHaveBeenCalled();
    } finally { view.unmount(); sessionStorage.removeItem(readerKey); vi.useRealTimers(); }
  });

  it("reports a Pi coach trace only after the intervention card is mounted", async () => {
    const { api } = dependencies();
    const jobId = "job-coach-render-1";
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      lastSeq: 0,
      suggestions: [],
      followUp: null,
      semanticFollowUp: null,
      coachDecision: null,
      coachHistory: [],
    });
    const coachEvent = {
      meetingId: "meeting-1",
      seq: 1,
      eventId: "coach-event-1",
      type: "meeting.intelligence.applied",
      aggregateType: "meeting_intelligence",
      aggregateId: jobId,
      occurredAtMs: 9_000,
      correlationId: "meeting-1",
      causationId: jobId,
      idempotencyKey: `meeting.intelligence.applied:${jobId}`,
      payload: {
        source: "llm_first",
        job_id: jobId,
        batch_id: "batch-coach-render-1",
        provider: "openai_compatible_gateway",
        model: "fixture-model",
        llm_called: true,
        llm_call_status: "called",
        evidence: {
          segment_ids: ["segment-1"],
          quote: "负责人还没有确定",
          evidence_hash: "hash-1",
          state_revision: 1,
        },
        coach_intervention: {
          say_this: "可以把周五作为目标，但请先确认负责人。",
          why_now: "当前承诺缺少明确负责人。",
          evidence_segment_ids: ["segment-1"],
          evidence_quote: "负责人还没有确定",
          urgency: "high",
          event_type: "commitment_risk",
          title: "先限定承诺条件",
          confidence: 0.92,
          provenance_version: "realtime_coach_provenance.v1",
          origin: "pi",
          status: "intervention",
          status_reason: "intervention_submitted",
          decision_reason: "负责人尚未确定。",
          run_id: "coach-run-render-1",
          decision_id: "coach-decision-render-1",
          valid_until_ms: Date.now() + 60_000,
          lifecycle_action: "retain",
        },
        coach_decision: {
          provenance_version: "realtime_coach_provenance.v1",
          origin: "pi",
          status: "intervention",
          status_reason: "intervention_submitted",
          decision_reason: "负责人尚未确定。",
          run_id: "coach-run-render-1",
          decision_id: "coach-decision-render-1",
          meeting_id: "meeting-1",
          job_id: jobId,
          triggered: true,
          valid_until_ms: Date.now() + 60_000,
          lifecycle_action: "retain",
        },
      },
      publishedAtMs: null,
    };
    const transport: MeetingEventTransport = {
      kind: "sse",
      subscribe(subscription) {
        subscription.onConnection("live");
        subscription.onEvents([coachEvent]);
        return () => undefined;
      },
    };

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    const card = await screen.findByTestId("follow-up-card");
    expect(card).toHaveAttribute("data-ui-render-card", "coach");
    expect(card).toHaveAttribute("data-ui-render-job-id", jobId);
    await waitFor(() => expect(api.markUiRendered).toHaveBeenCalledWith(jobId, 1, 0));
  });

  it("flushes and ends microphone capture before requesting post-meeting processing", async () => {
    const user = userEvent.setup();
    const order: string[] = [];
    const { api, transport } = dependencies();
    vi.mocked(api.endMeeting).mockImplementation(async () => {
      order.push("api-end");
    });
    const microphone = microphoneController({
      phase: "recording",
      asrReady: true,
      elapsedMs: 12_000,
      statusMessage: "实时识别已就绪",
    });
    vi.mocked(microphone.end).mockImplementation(async () => {
      order.push("audio-end");
    });
    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphone}
      />,
    );
    await screen.findByText("支付服务周五上线，但是负责人还没确定。");
    await user.click(screen.getByRole("button", { name: "结束并整理" }));

    await waitFor(() => expect(api.endMeeting).toHaveBeenCalledWith("meeting-1"));
    expect(order).toEqual(["audio-end", "api-end"]);
  });

  it("retries the end request while the backend finalizes a disconnected ASR stream", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    vi.mocked(api.endMeeting)
      .mockRejectedValueOnce(new ApiError(
        409,
        "Realtime ASR is still finalizing; retry ending the meeting.",
        { detail: { error: "asr_finalization_pending" } },
      ))
      .mockResolvedValueOnce(undefined);
    const microphone = microphoneController({
      phase: "recording",
      asrReady: true,
      elapsedMs: 12_000,
      statusMessage: "实时识别已就绪",
    });
    vi.mocked(microphone.end).mockResolvedValue(undefined);
    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphone}
      />,
    );
    await screen.findByText("支付服务周五上线，但是负责人还没确定。");
    await user.click(screen.getByRole("button", { name: "结束并整理" }));

    await waitFor(() => expect(api.endMeeting).toHaveBeenCalledTimes(2), { timeout: 2_000 });
    expect(api.endMeeting).toHaveBeenLastCalledWith("meeting-1");
  });

  it("does not show an unsupported pause command for system-audio capture", async () => {
    const { api, transport } = dependencies();
    const systemAudio = microphoneController({
      phase: "recording",
      asrReady: false,
      inputLevelAvailable: true,
      statusMessage: "已连接但当前无系统声音",
      systemAudioHealth: {
        transportReady: true,
        pcmSeen: true,
        audiblePcmSeen: false,
        asrReady: false,
      },
    });
    systemAudio.inputSource = "system_audio";
    systemAudio.supportsPause = false;

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={systemAudio}
      />,
    );

    await screen.findByText("支付服务周五上线，但是负责人还没确定。");
    expect(screen.queryByRole("button", { name: "暂停录音" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /采集健康：采集正常 · 当前静音/ })).toBeVisible();
    expect(screen.getByLabelText("系统音频分层健康状态")).toHaveTextContent("传输已连接PCM已接收声音当前静音识别准备中");
    expect(screen.getByText("已连接但当前无系统声音")).toBeVisible();
    expect(screen.getByRole("button", { name: "结束并整理" })).toBeVisible();
  });

  it("opens recent meetings from the start screen", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const onOpenMeeting = vi.fn();
    vi.mocked(api.listMeetings).mockResolvedValue({
      meetings: [{
        meetingId: "meeting-history",
        title: "网关改造评审",
        phase: "ended",
        startedAtMs: 1_700_000_000_000,
        endedAtMs: 1_700_000_300_000,
        createdAtMs: 1_700_000_000_000,
        updatedAtMs: 1_700_000_300_000,
        segmentCount: 12,
        suggestionCount: 2,
        audioDurationMs: 300_000,
        hasMinutes: true,
      }],
    });

    render(
      <LiveMeetingWorkbench
        meetingId={null}
        api={api}
        transport={transport}
        microphoneController={microphoneController()}
        onCreateMeeting={() => "rec-new"}
        onOpenMeeting={onOpenMeeting}
      />,
    );

    expect(screen.queryByRole("button", { name: "试用示例" })).not.toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "打开会议：网关改造评审" }));
    expect(onOpenMeeting).toHaveBeenCalledWith("meeting-history");

    await user.click(screen.getByRole("button", { name: "会议操作：网关改造评审" }));
    await user.click(screen.getByRole("menuitem", { name: "管理本地数据：网关改造评审" }));
    await user.click(screen.getByRole("radio", { name: /整场会议/ }));
    await user.click(screen.getByRole("button", { name: "删除整场会议" }));
    await waitFor(() => expect(api.deleteMeeting).toHaveBeenCalledWith("meeting-history", "all"));
    expect(screen.queryByRole("button", { name: "打开会议：网关改造评审" })).not.toBeInTheDocument();
  });

  it.each([false, true])("submits an import retry from the full page through HttpMeetingApi with HTTP failure=%s", async (fail) => {
    const user = userEvent.setup();
    const meetingId = "import/模拟录音";
    const retryPath = `/v2/meetings/${encodeURIComponent(meetingId)}/import-job/retry`;
    let job = { id: "import-job", meeting_id: meetingId, status: "failed", stage: "transcribing", progress: 40, error_class: "LocalASRUnavailable", error_message: "本地转写组件尚未就绪", source_available: true, retryable: true, updated_at_ms: 2000 };
    const previousFetch = globalThis.fetch;
    const jsonResponse = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), "http://localhost:8768").pathname;
      if (path === retryPath && init?.method === "POST") {
        expect(JSON.parse(String(init.body))).toEqual({});
        if (fail) return jsonResponse({ detail: "导入重试服务暂不可用，请稍后重试。" }, 503);
        job = { ...job, status: "pending", stage: "reading", error_class: "", error_message: "", retryable: false, updated_at_ms: 3000 };
        return jsonResponse({ import_job: job });
      }
      if (path.endsWith("/snapshot")) return jsonResponse({ meeting_id: meetingId, title: "模拟录音导入", last_seq: 1, segments: [], suggestions: [], runtime: { phase: "live" }, import_job: job });
      if (path.endsWith("/speakers")) return jsonResponse({ speakers: [] });
      if (path.endsWith("/transcript")) return jsonResponse({ meeting_id: meetingId, segments: [], has_more: false, next_after_transcript_seq: 0 });
      return previousFetch(input, init);
    });
    vi.stubGlobal("fetch", fetcher);
    const api = new HttpMeetingApi("http://localhost:8768");
    const { transport } = dependencies();
    const microphone = microphoneController();
    render(<LiveMeetingWorkbench meetingId={meetingId} api={api} transport={transport} microphoneController={microphone} />);
    const panel = await screen.findByRole("region", { name: "本地录音导入状态" });
    expect(within(panel).getByRole("link", { name: "下载原始录音" })).toHaveAttribute("href", `http://localhost:8768/v2/meetings/${encodeURIComponent(meetingId)}/import-job/original`);
    await user.click(within(panel).getByRole("button", { name: "重试本次录音导入" }));
    await waitFor(() => expect(fetcher).toHaveBeenCalledWith(`http://localhost:8768${retryPath}`, expect.objectContaining({ method: "POST", body: "{}" })));
    expect(fetcher.mock.calls.filter(([input, init]) => String(input).endsWith("/import-job/retry") && init?.method === "POST")).toHaveLength(1);
    if (fail) expect(await within(panel).findByText("导入重试服务暂不可用，请稍后重试。")).toBeVisible();
    else await waitFor(() => expect(panel).toHaveTextContent("正在处理导入录音"));
    expect(microphone.start).not.toHaveBeenCalled();
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  });

  it.each(["failed", "pending"] as const)("opens an imported %s recording in its own recovery view and never starts device capture", async (status) => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const microphone = microphoneController();
    const imported = { ...realSnapshot(), importJob: { id: "import-job-1", meetingId: "meeting-1", status, stage: "transcribing" as const, progress: 40, errorClass: status === "failed" ? "LocalASRUnavailable" : null,
      errorMessage: status === "failed" ? "本地转写组件尚未就绪" : null, retryable: status === "failed", updatedAtMs: 2000 }, runtime: { ...realSnapshot().runtime, phase: "live" as const } };
    vi.mocked(api.getSnapshot).mockResolvedValue(imported);
    vi.mocked(api.retryImportJob).mockImplementation(async () => {
      const job = { ...imported.importJob, status: "pending" as const, errorMessage: null, errorClass: null, retryable: false, updatedAtMs: 3000 };
      vi.mocked(api.getSnapshot).mockResolvedValue({ ...imported, importJob: job });
      return job;
    });
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={microphone} />);
    expect(await screen.findByRole("tab", { name: "复盘" })).toBeVisible();
    const panel = screen.getByRole("region", { name: "本地录音导入状态" });
    expect(panel).toHaveTextContent("此页面不会启动麦克风或系统声音采集");
    expect(screen.queryByRole("button", { name: /立即开始录音|恢复录音|结束并整理/ })).not.toBeInTheDocument();
    if (status === "failed") {
      expect(panel).toHaveTextContent("本地转写组件尚未就绪");
      await user.click(within(panel).getByRole("button", { name: "重试本次录音导入" }));
      await waitFor(() => expect(panel).toHaveTextContent("正在处理导入录音"));
      expect(api.retryImportJob).toHaveBeenCalledExactlyOnceWith("meeting-1");
      expect(screen.queryByRole("button", { name: "重试本次录音导入" })).not.toBeInTheDocument();
    } else expect(api.retryImportJob).not.toHaveBeenCalled();
    expect(microphone.start).not.toHaveBeenCalled();
    expect(api.createMeeting).not.toHaveBeenCalled();
    expect(api.importRecording).not.toHaveBeenCalled();
    expect(api.regenerateDocument).not.toHaveBeenCalled();
  });

  it("shows review including meeting answers and saved recording after meeting end", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    const onBackToMeetings = vi.fn();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      activePartial: null,
      decisionCandidates: [],
      actionItems: [],
      risks: [],
      runtime: { ...realSnapshot().runtime, phase: "ended" },
      minutes: {
        meetingId: "meeting-1",
        jobId: "job-minutes",
        version: 1,
        status: "ready",
        markdown: "# 会议结论\n\n确认灰度发布。\n\n## 行动项\n\n- 张三跟进",
        structured: {
          decisions: ["确认灰度发布"],
          action_items: [{ item: "张三跟进", owner: "张三", deadline: "周五" }],
          risks: ["回滚负责人尚未确认"],
          open_questions: ["P99 阈值是多少"],
        },
        createdAtMs: 9_000,
        updatedAtMs: 9_000,
      },
      reviewJobs: {
        minutes: { id: "job-minutes", meetingId: "meeting-1", kind: "minutes", status: "succeeded", attempts: 1, maxAttempts: 3, errorClass: null, output: null, updatedAtMs: 9_000, completedAtMs: 9_000 },
        approach: { id: "job-approach", meetingId: "meeting-1", kind: "approach", status: "succeeded", attempts: 1, maxAttempts: 3, errorClass: null, output: null, updatedAtMs: 9_000, completedAtMs: 9_000 },
        index: { id: "job-index", meetingId: "meeting-1", kind: "index", status: "succeeded", attempts: 1, maxAttempts: 3, errorClass: null, output: null, updatedAtMs: 9_000, completedAtMs: 9_000 },
      },
    });

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        onBackToMeetings={onBackToMeetings}
      />,
    );

    expect(await screen.findByRole("tab", { name: "复盘" })).toBeVisible();
    expect(screen.getByRole("heading", { level: 1, name: "支付服务发布评审" })).toBeVisible();
    expect(screen.queryByRole("heading", { level: 1, name: "实时会议" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "复盘", "决策与待办", "会中建议与问答", "会议文字", "录音",
    ]);
    expect(screen.getByRole("heading", { level: 3, name: "会议结论" })).toBeVisible();
    expect(screen.getByRole("heading", { level: 3, name: "行动项" })).toBeVisible();
    expect(screen.getByText(/确认灰度发布/)).toBeVisible();
    expect(screen.getByRole("list")).toHaveTextContent("张三跟进");
    expect(screen.queryByRole("button", { name: "结束并整理" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "决策与待办" }));
    expect(screen.getByRole("heading", { level: 2, name: "决策与待办" })).toBeVisible();
    expect(screen.getByText("确认灰度发布")).toBeVisible();
    expect(screen.getByText("张三跟进")).toBeVisible();
    expect(screen.getByText("负责人：张三 · 截止：周五")).toBeVisible();
    expect(screen.getByText("回滚负责人尚未确认")).toBeVisible();
    expect(screen.getByText("P99 阈值是多少")).toBeVisible();

    await user.click(screen.getByRole("button", { name: "导出会议" }));
    await user.click(screen.getByRole("menuitem", { name: "JSON" }));
    await waitFor(() => expect(api.exportMeeting).toHaveBeenCalledWith("meeting-1", "json"));
    expect(screen.getByText("已导出 JSON")).toBeVisible();

    await screen.findByRole("button", { name: "返回会议列表" });
    await user.click(screen.getByRole("button", { name: "返回会议列表" }));
    expect(onBackToMeetings).toHaveBeenCalledOnce();

    await user.click(screen.getByRole("tab", { name: "会议文字" }));
    await user.click(screen.getByRole("button", { name: /在录音中定位到/ }));
    expect(screen.getByRole("tab", { name: "录音" })).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(api.getAudio).toHaveBeenCalledWith("meeting-1", expect.any(AbortSignal)));
    expect(document.querySelector("audio")).toHaveAttribute("src", "/audio.wav");
    expect(screen.getByText("录音分片")).toBeVisible();
  });

  it("recovers decisions and actions from markdown-only legacy minutes", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      activePartial: null,
      decisionCandidates: [],
      actionItems: [],
      risks: [],
      runtime: { ...realSnapshot().runtime, phase: "ended" },
      minutes: {
        meetingId: "meeting-1",
        jobId: "legacy-minutes",
        version: 1,
        status: "ready",
        markdown: [
          "# 会议纪要",
          "## 已确认决策",
          "- 先灰度 5%",
          "## 行动项",
          "- 确认回滚负责人 (owner: 李四, deadline: 上线前)",
          "## 风险",
          "- P99 延迟超标",
          "## 未闭环问题",
          "- 监控 owner 是谁",
        ].join("\n"),
        structured: null,
        createdAtMs: 9_000,
        updatedAtMs: 9_000,
      },
    });

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
      />,
    );

    await user.click(await screen.findByRole("tab", { name: "决策与待办" }));
    expect(screen.getByText("先灰度 5%")).toBeVisible();
    expect(screen.getByText("确认回滚负责人")).toBeVisible();
    expect(screen.getByText("负责人：李四 · 截止：上线前")).toBeVisible();
    expect(screen.getByText("P99 延迟超标")).toBeVisible();
    expect(screen.getByText("监控 owner 是谁")).toBeVisible();
  });

  it("shows semantic-quality pause instead of provider failure after meeting end", async () => {
    const { api, transport } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      activePartial: null,
      runtime: { ...realSnapshot().runtime, phase: "ended" },
      diagnostics: {
        formal_derivation_status: "suppressed_by_asr_semantic_quality",
        degradation_reasons: ["asr_semantic_quality_blocked"],
      },
      reviewJobs: {
        minutes: { id: "job-minutes", meetingId: "meeting-1", kind: "minutes", status: "failed", attempts: 3, maxAttempts: 3, errorClass: "HTTPException", output: null, updatedAtMs: 9_000, completedAtMs: 9_000 },
        approach: { id: "job-approach", meetingId: "meeting-1", kind: "approach", status: "failed", attempts: 3, maxAttempts: 3, errorClass: "HTTPException", output: null, updatedAtMs: 9_000, completedAtMs: 9_000 },
        index: { id: "job-index", meetingId: "meeting-1", kind: "index", status: "succeeded", attempts: 1, maxAttempts: 3, errorClass: null, output: null, updatedAtMs: 9_000, completedAtMs: 9_000 },
      },
    });

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    expect(await screen.findByText("会议纪要：识别质量不足，已暂停")).toBeVisible();
    expect(screen.getByText("分析建议：识别质量不足，已暂停")).toBeVisible();
    expect(screen.getByText(/正式会议纪要已暂停/)).toBeVisible();
    expect(screen.getByText(/分析建议生成已暂停/)).toBeVisible();
    expect(screen.queryByText("会议纪要：生成失败")).not.toBeInTheDocument();
  });

  it("keeps ended input status authoritative over local microphone detection", async () => {
    const { api, transport } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      activePartial: null,
      runtime: {
        ...realSnapshot().runtime,
        phase: "ended",
        recording: { state: "idle", label: "录音已保存", level: null, detail: null },
        input: { state: "idle", label: "输入已结束", level: 0, detail: null },
      },
    });
    const microphone = microphoneController({
      phase: "connecting",
      inputLevel: 0.8,
      elapsedMs: 99_000,
      statusMessage: "正在检测麦克风",
    });

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphone}
      />,
    );

    expect(await screen.findByRole("heading", { level: 1, name: "支付服务发布评审" })).toBeVisible();
    expect(screen.getByRole("button", { name: /采集健康：会议已结束；录音和文字已保存/ })).toBeVisible();
    expect(screen.queryByRole("button", { name: "结束并整理" })).not.toBeInTheDocument();
  });

  it("does not present stale active recording fields after an ended snapshot", async () => {
    const { api, transport } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      activePartial: null,
      runtime: { ...realSnapshot().runtime, phase: "ended" },
    });

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphoneController({ phase: "recording", inputLevel: 0.9 })}
      />,
    );

    expect(await screen.findByRole("button", { name: /采集健康：会议已结束；录音和文字已保存/ })).toBeVisible();
    expect(screen.queryByRole("button", { name: "结束并整理" })).not.toBeInTheDocument();
  });

  it("shows the interrupted transcript range while local backfill is running", async () => {
    const { api, transport } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      diagnostics: {
        transcript_backfill: {
          schema_version: "transcript_backfill.v1",
          status: "running",
          capture_epoch: 1,
          start_ms: 300,
          end_ms: 1_800,
        },
      },
    });

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    expect(await screen.findByText("正在补齐中断处文字")).toBeVisible();
    expect(screen.getByText("0:00–0:01 · 已有正文仍可查看。")).toBeVisible();
    expect(screen.getByText(/本提示不表示录音已完整保存/)).toBeVisible();
    expect(screen.getByRole("button", { name: /采集健康：录音待恢复/ })).toBeVisible();
  });

  it("keeps completed and failed transcript backfill states explicit", async () => {
    const { api, transport } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      diagnostics: {
        transcript_backfill: {
          schema_version: "transcript_backfill.v1",
          status: "completed",
          capture_epoch: 1,
          start_ms: 0,
          end_ms: 2_000,
        },
      },
    });
    const view = render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    expect(await screen.findByText("这段中断处文字已补齐")).toBeVisible();
    expect(screen.getByText(/0:00–0:02.*不代表全场文字已经人工确认/)).toBeVisible();

    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      diagnostics: {
        transcript_backfill: {
          schema_version: "transcript_backfill.v1",
          status: "failed",
          capture_epoch: 1,
          start_ms: 0,
          end_ms: 2_000,
        },
      },
    });
    view.unmount();
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    expect(await screen.findByText("中断处文字暂未补齐")).toBeVisible();
    expect(screen.getByText(/0:00–0:02.*这段文字可能仍有缺口/)).toBeVisible();
    expect(screen.getByText(/本提示不表示录音已完整保存/)).toBeVisible();
  });

  it("does not enter review until the backend confirms that the meeting ended", async () => {
    const { api, transport } = dependencies();
    const microphone = microphoneController({
      phase: "ended",
      asrReady: false,
      statusMessage: "录音已安全封存，正在整理",
    });

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphone}
      />,
    );

    expect(await screen.findByRole("heading", { level: 1, name: "支付服务发布评审" })).toBeVisible();
    expect(screen.queryByRole("heading", { level: 1, name: "会议复盘" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "直接结束并整理" })).toBeVisible();
  });

  it("keeps the meeting end command available after microphone interruption", async () => {
    const { api, transport } = dependencies();
    vi.mocked(api.getSnapshot).mockResolvedValue({
      ...realSnapshot(),
      runtime: {
        ...realSnapshot().runtime,
        phase: "unknown",
        recording: { state: "error", label: "录音中断", level: null, detail: "连接已断开" },
        input: { state: "error", label: "不可用", level: 0, detail: "连接已断开" },
      },
    });
    const microphone = microphoneController({
      phase: "error",
      error: "系统麦克风已停止，会议文字可能不再更新",
      statusMessage: "系统麦克风已停止，会议文字可能不再更新",
    });

    render(
      <LiveMeetingWorkbench
        meetingId="meeting-1"
        api={api}
        transport={transport}
        microphoneController={microphone}
      />,
    );

    expect(await screen.findByRole("button", { name: "立即恢复录音" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "结束并整理" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "直接结束并整理" })).toBeVisible();
  });

  it("restores computer-only sharing after interruption without a stale draft or a mic request", async () => {
    const { api, transport } = dependencies();
    const share = vi.fn();
    Object.assign(navigator.mediaDevices, { getDisplayMedia: share });
    const microphone = microphoneController({
      phase: "error", captureInterrupted: true, captureMeetingId: "meeting-1",
      webAudioMode: "meeting_audio", shareEnded: true, error: "电脑声音共享已停止",
      activePartial: { segmentId: "unconfirmed", text: "停止共享前的临时文字", startedAtMs: 1, updatedAtMs: 2 },
    });
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={microphone} />);
    fireEvent.click(await screen.findByRole("button", { name: "立即恢复录音" }));
    const dialog = within(await screen.findByRole("dialog", { name: "准备开始会议" }));
    expect(dialog.getByRole("button", { name: "仅电脑声音" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByText("停止共享前的临时文字")).not.toBeInTheDocument();
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    expect(share).not.toHaveBeenCalled();
  });

  it("shows realtime meeting facts with strict candidate labels and persists confirm or dismiss actions", async () => {
    const user = userEvent.setup();
    const { api, transport } = dependencies();

    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} />);

    await user.click(await screen.findByRole("tab", { name: "询问 AI" }));
    await user.click(await screen.findByText("会议事实与待办"));
    const facts = await screen.findByRole("region", { name: "会议事实" });
    expect(within(facts).getByText("候选决策")).toBeVisible();
    expect(within(facts).getByText("已确认决策")).toBeVisible();
    expect(within(facts).getByText("先灰度 5%")).toBeVisible();
    expect(within(facts).getByText("错误率超过 1% 就回滚")).toBeVisible();
    expect(within(facts).getByText("负责人：张三 · 截止：周五")).toBeVisible();
    expect(within(facts).getByText("应对：超过 900ms 立即回滚")).toBeVisible();

    await user.click(within(facts).getByRole("button", { name: "查看“先灰度 5%”的依据" }));
    const segment = screen.getByText("支付服务周五上线，但是负责人还没确定。").closest(".transcript-segment");
    await waitFor(() => expect(segment).toHaveClass("is-evidence-target"));
    expect(screen.getByRole("button", { name: "返回实时副驾" })).toBeVisible();

    await user.click(screen.getByRole("button", { name: "返回实时副驾" }));
    await waitFor(() => expect(screen.getByLabelText("实时副驾视图")).toHaveFocus());
    expect(screen.queryByRole("button", { name: "返回实时副驾" })).not.toBeInTheDocument();

    await user.click(within(facts).getByRole("button", { name: "确认候选决策“先灰度 5%”" }));
    expect(api.saveFactStatus).toHaveBeenCalledWith("meeting-1", "decision", "decision-1", "confirmed");

    await user.click(within(facts).getByRole("button", { name: "忽略候选风险“P99 延迟可能超标”" }));
    expect(api.saveFactStatus).toHaveBeenCalledWith("meeting-1", "risk", "risk-1", "dismissed");
    await waitFor(() => expect(within(facts).queryByText("P99 延迟可能超标")).not.toBeInTheDocument());

    expect(screen.getByRole("heading", { name: "当前议题" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "未闭环问题" })).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "实时副驾" }));
    expect(screen.getByRole("heading", { name: "AI 实时教练" })).toBeVisible();
    expect(screen.queryByRole("region", { name: "会议事实" })).not.toBeInTheDocument();
  });
});

it.each([false, true])("saves the meeting knowledge scope before starting capture (failure=%s)", async (fail) => {
  const user = userEvent.setup(); const { api, transport } = dependencies(); const capture = microphoneController();
  const knowledge = { listProjects: vi.fn().mockResolvedValue({ items: [], nextCursor: null, hasMore: false }), saveMeetingContext: fail ? vi.fn().mockRejectedValue(new Error("资料范围保存失败，尚未开始会议。")) : vi.fn().mockResolvedValue({ revision: 1 }) } as unknown as KnowledgeApi;
  render(<LiveMeetingWorkbench meetingId={null} api={api} knowledgeApi={knowledge} transport={transport} onCreateMeeting={() => "meeting-1"} microphoneController={capture} />);
  await confirmMeetingPreflight(user);
  await waitFor(() => expect(knowledge.saveMeetingContext).toHaveBeenCalledWith("meeting-1", { projectId: null, folderId: null, documentIds: null }));
  if (fail) { expect(capture.start).not.toHaveBeenCalled(); await screen.findByText("资料范围保存失败，尚未开始会议。"); expect(api.deleteMeeting).toHaveBeenCalledWith("meeting-1"); }
  else { await waitFor(() => expect(capture.start).toHaveBeenCalled()); expect(vi.mocked(knowledge.saveMeetingContext).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(capture.start).mock.invocationCallOrder[0]); }
});

function wireLiveProfileHttp(api: MeetingApi, read: () => Response | Promise<Response>, write?: () => Response | Promise<Response>) {
  const previous = vi.mocked(fetch).getMockImplementation();
  const fetcher = vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/preparation/versions")) return Promise.resolve(new Response(JSON.stringify({ versions: [] }), { headers: { "content-type": "application/json" } }));
    if (url.endsWith("/preparation")) {
      if (options?.method === "PUT") return Promise.resolve(write ? write() : new Response("{}", { headers: { "content-type": "application/json" } }));
      return Promise.resolve(read());
    }
    return previous?.(input, options) ?? Promise.reject(new Error(`Unexpected route ${url}`));
  });
  vi.stubGlobal("fetch", fetcher); const http = new HttpMeetingApi();
  api.getMeetingPreparation = http.getMeetingPreparation.bind(http);
  api.getMeetingPreparationVersions = http.getMeetingPreparationVersions.bind(http);
  api.saveMeetingPreparation = http.saveMeetingPreparation.bind(http);
  return fetcher;
}
const profileResponse = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

it.each(["", "订单评审"])("persists default settings through real HTTP before capture with optional title '%s'", async (title) => {
  const profile = "participation";
  const user = userEvent.setup(); const { api, transport } = dependencies(); const capture = microphoneController();
  const fetcher = wireLiveProfileHttp(api, () => profileResponse({ meeting_id: "rec-profile", live_analysis_profile: profile }));
  const order: string[] = [];
  const save = api.saveMeetingPreparation.bind(api);
  api.saveMeetingPreparation = async (...args) => { await save(...args); order.push("preparation-committed"); };
  vi.mocked(capture.start).mockImplementation(async () => { order.push("capture-started"); });
  render(<LiveMeetingWorkbench meetingId={null} api={api} transport={transport} microphoneController={capture} onCreateMeeting={() => "rec-profile"} />);
  await user.click(screen.getByRole("button", { name: "开始会议" }));
  const dialog = await screen.findByRole("dialog", { name: "准备开始会议" });
  await within(dialog).findByText("本地中文实时识别可用");
  expect(within(dialog).queryByRole("radio", { name: "帮助我参与讨论" })).not.toBeInTheDocument();
  if (title) await user.type(within(dialog).getByLabelText(/会议名称/), title);
  await completeDialogMicrophoneCheck(dialog); await user.click(within(dialog).getByLabelText("我已告知参会者并确认可以录音")); await user.click(within(dialog).getByRole("button", { name: "开始会议" }));
  await waitFor(() => expect(capture.start).toHaveBeenCalledWith("rec-profile", expect.any(Object)));
  expect(vi.mocked(api.createMeeting).mock.calls[0][1]).toBe(title || null);
  const puts = fetcher.mock.calls.filter(([url, init]) => String(url).endsWith("/preparation") && init?.method === "PUT");
  expect(puts).toHaveLength(1); const body = JSON.parse(String(puts[0][1]?.body));
  expect(body.live_analysis_profile).toBe(profile); expect(body).not.toHaveProperty("meeting_goal"); expect(body).not.toHaveProperty("participant_role");
  expect(order).toEqual(["preparation-committed", "capture-started"]);
});

it("recovers an old preparation via HTTP and preserves the legacy mode without showing goal fields", async () => {
  const user = userEvent.setup(); const { api, transport } = dependencies(); const capture = microphoneController();
  const fetcher = wireLiveProfileHttp(api, () => profileResponse({ meeting_id: "meeting-1", version: 1 }));
  render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
  await user.click(await screen.findByRole("button", { name: "恢复录音" }));
  const dialog = await screen.findByRole("dialog", { name: "准备开始会议" });
  expect(within(dialog).queryByRole("radio", { name: /帮助我参与讨论|优先回答听到的问题/ })).not.toBeInTheDocument();
  expect(capture.start).not.toHaveBeenCalled();
  await within(dialog).findByText("本地中文实时识别可用"); await completeDialogMicrophoneCheck(dialog);
  expect(within(dialog).queryByPlaceholderText("本场会议需要达成什么结果")).not.toBeInTheDocument();
  await user.click(within(dialog).getByLabelText("我已告知参会者并确认可以录音")); await user.click(within(dialog).getByRole("button", { name: "开始会议" }));
  await waitFor(() => expect(capture.start).toHaveBeenCalled());
  const writes = fetcher.mock.calls.filter(([url, init]) => String(url).endsWith("/preparation") && init?.method === "PUT");
  expect(writes).toHaveLength(1);
  const body = JSON.parse(String(writes[0][1]?.body));
  expect(body).toMatchObject({ live_analysis_profile: "legacy", notice_acknowledged: true });
  expect(body).not.toHaveProperty("meeting_goal");
  expect(fetcher.mock.calls.findIndex(([, init]) => init?.method === "PUT")).toBeGreaterThan(fetcher.mock.calls.findIndex(([url, init]) => String(url).endsWith("/preparation") && init?.method === undefined));
});

it("does not use the new-meeting default after a failed recovery read and only retries GET on user request", async () => {
  const user = userEvent.setup(); const { api, transport } = dependencies(); const capture = microphoneController(); let unavailable = true;
  const fetcher = wireLiveProfileHttp(api, () => unavailable ? profileResponse({ detail: "准备读取失败" }, 503) : profileResponse({ meeting_id: "meeting-1", live_analysis_profile: "participation" }));
  render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
  await user.click(await screen.findByRole("button", { name: "恢复录音" }));
  const dialog = await screen.findByRole("dialog", { name: "准备开始会议" }); await within(dialog).findByRole("button", { name: "重新读取本场帮助方式" });
  expect(within(dialog).getByRole("button", { name: "开始会议" })).toBeDisabled();
  expect(within(dialog).queryByRole("radio", { name: /帮助我参与讨论|优先回答听到的问题/ })).not.toBeInTheDocument();
  expect(fetcher.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(false); expect(api.createMeeting).not.toHaveBeenCalled(); expect(capture.start).not.toHaveBeenCalled();
  unavailable = false; await user.click(within(dialog).getByRole("button", { name: "重新读取本场帮助方式" }));
  await waitFor(() => expect(within(dialog).queryByRole("button", { name: "重新读取本场帮助方式" })).not.toBeInTheDocument());
  expect(fetcher.mock.calls.filter(([url]) => String(url).endsWith("/preparation")).length).toBeGreaterThan(1);
  expect(fetcher.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(false); expect(capture.start).not.toHaveBeenCalled();
});

it("keeps the saved legacy profile even when no first-audio lock exists", async () => {
  const user = userEvent.setup(); const { api, transport } = dependencies();
  const empty = { ...realSnapshot(), segments: [], activePartial: null, archivedSegmentCount: 0, audio: { status: "unknown" as const, chunkCount: 0, durationMs: 0, fileSizeBytes: 0, tracks: [] } };
  vi.mocked(api.getSnapshot).mockResolvedValue(empty); vi.mocked(api.getTranscript).mockResolvedValue([]);
  const fetcher = wireLiveProfileHttp(api, () => profileResponse({ meeting_id: "meeting-1", live_analysis_profile: "legacy" }));
  render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={microphoneController()} />);
  expect(screen.queryByRole("radio", { name: /帮助我参与讨论|优先回答听到的问题/ })).not.toBeInTheDocument();
  await confirmMeetingPreflight(user, "恢复录音");
  const write = fetcher.mock.calls.find(([, init]) => init?.method === "PUT");
  expect(JSON.parse(String(write?.[1]?.body)).live_analysis_profile).toBe("legacy");
});

it("respects the host's first-audio lock before any audio chunk or final text is available", async () => {
  const user = userEvent.setup(); const { api, transport } = dependencies();
  const empty = { ...realSnapshot(), liveAnalysisProfile: "participation" as const, liveAnalysisProfileLocked: true, segments: [], activePartial: null, audio: { status: "unknown" as const, chunkCount: 0, durationMs: 0, fileSizeBytes: 0, tracks: [] } };
  vi.mocked(api.getSnapshot).mockResolvedValue(empty); vi.mocked(api.getTranscript).mockResolvedValue([]);
  const fetcher = wireLiveProfileHttp(api, () => profileResponse({ meeting_id: "meeting-1", live_analysis_profile: "participation" }));
  render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={microphoneController()} />);
  expect(screen.queryByRole("radio", { name: /帮助我参与讨论|优先回答听到的问题/ })).not.toBeInTheDocument();
  await confirmMeetingPreflight(user, "恢复录音");
  const write = fetcher.mock.calls.find(([, init]) => init?.method === "PUT");
  expect(JSON.parse(String(write?.[1]?.body)).live_analysis_profile).toBe("participation");
});

it("keeps a restored bound meeting ID while reading its original mode and never captures before explicit start", async () => {
  const user = userEvent.setup(); const { api, transport } = dependencies(); const materials = preparedMaterials(); const capture = microphoneController(); const newId = vi.fn(() => "wrong-new-id");
  sessionStorage.setItem(MATERIAL_START_KEY, JSON.stringify({ meetingId: "rec_bound", setId: "prepared-set", setRevision: 4, key: "original-key", created: true, title: null, inputSource: "microphone" }));
  vi.mocked(materials.get).mockResolvedValue({ material_set: { id: "prepared-set", state: "bound", meeting_id: "rec_bound", revision: 5, context_revision: 2 }, attachments: [] });
  const fetcher = wireLiveProfileHttp(api, () => profileResponse({ meeting_id: "rec_bound", live_analysis_profile: "legacy" }));
  render(<LiveMeetingWorkbench meetingId={null} api={api} materialsApi={materials} transport={transport} microphoneController={capture} onCreateMeeting={newId} />);
  await screen.findByText(/上次会议准备已恢复/); await user.click(screen.getByRole("button", { name: "开始会议" }));
  const dialog = await screen.findByRole("dialog", { name: "准备开始会议" });
  await within(dialog).findByText("本地中文实时识别可用");
  await waitFor(() => expect(within(dialog).queryByText(/正在读取已有会议的设置/)).not.toBeInTheDocument());
  expect(fetcher.mock.calls.some(([url]) => String(url) === "/v2/meetings/rec_bound/preparation")).toBe(true);
  expect(fetcher.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(false);
  expect(capture.start).not.toHaveBeenCalled(); expect(newId).not.toHaveBeenCalled(); expect(api.createMeeting).not.toHaveBeenCalled();
  await user.click(within(dialog).getByRole("button", { name: "取消" }));
  expect(sessionStorage.getItem(MATERIAL_START_KEY)).toContain("rec_bound");
});

it("shows a server audio-lock race in Chinese and does not capture or delete the existing meeting", async () => {
  const user = userEvent.setup(); const { api, transport } = dependencies(); const capture = microphoneController();
  const empty = { ...realSnapshot(), segments: [], activePartial: null, audio: { status: "unknown" as const, chunkCount: 0, durationMs: 0, fileSizeBytes: 0, tracks: [] } };
  vi.mocked(api.getSnapshot).mockResolvedValue(empty); vi.mocked(api.getTranscript).mockResolvedValue([]);
  const fetcher = wireLiveProfileHttp(api, () => profileResponse({ meeting_id: "meeting-1", live_analysis_profile: "legacy" }), () => profileResponse({ detail: { error: "live_analysis_profile_locked" } }, 409));
  render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
  await user.click(await screen.findByRole("button", { name: "恢复录音" })); const dialog = await screen.findByRole("dialog", { name: "准备开始会议" });
  await within(dialog).findByText("本地中文实时识别可用");
  await completeDialogMicrophoneCheck(dialog); await user.click(within(dialog).getByLabelText("我已告知参会者并确认可以录音")); await user.click(within(dialog).getByRole("button", { name: "开始会议" }));
  expect(await within(dialog).findByText(/本场已产生录音或会议文字，不能切换帮助方式/)).toBeVisible();
  expect(capture.start).not.toHaveBeenCalled(); expect(api.deleteMeeting).not.toHaveBeenCalled();
  expect(fetcher.mock.calls.filter(([, init]) => init?.method === "PUT")).toHaveLength(1);
  expect(fetcher.mock.calls.filter(([url]) => String(url).endsWith("/preparation")).length).toBeGreaterThan(1);
  expect(within(dialog).queryByRole("radio", { name: /帮助我参与讨论|优先回答听到的问题/ })).not.toBeInTheDocument();
});

describe("truthful automatic policy and unprocessed discussion through HttpMeetingApi", () => {
  function wire(api: MeetingApi, read: () => Record<string, unknown>) {
    const previous = globalThis.fetch;
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
      if (String(input).endsWith("/snapshot")) return reply(read());
      if (String(input).endsWith("/coach/request")) return reply({ job: { id: "explicit-new-request" } }, 202);
      return previous(input, init);
    });
    vi.stubGlobal("fetch", fetcher);
    const http = new HttpMeetingApi();
    api.getSnapshot = (id, signal) => http.getSnapshot(id, signal);
    api.requestRealtimeCoach = (id, request, answerId, signal, options) => http.requestRealtimeCoach(id, request, answerId, signal, options);
    api.getCoachRequestStatus = (id, jobId, signal) => http.getCoachRequestStatus(id, jobId, signal);
    return fetcher;
  }
  function snapshot(decision: string, input: number | null = 3, understood: number | null = 2, suffix = "existing") {
    const jobId = `presentation-${suffix}`;
    const provenance = { source: "llm_first", job_id: jobId, batch_id: "synthetic-runtime", provider: "synthetic", model: "fixture", llm_called: true, evidence: { segment_ids: ["segment-1"] } };
    const cardDecision = { ...provenance, origin: "pi", status: "intervention", job_id: jobId, decision_id: `decision-${suffix}`, prompt_profile: "participation", analysis_kind: "participation", topic_id: "payment-topic", analysis_basis_revision: 2, trigger_type: "user_request", valid_until_ms: Date.now() + 60_000, lifecycle_action: "retain" };
    const card = { ...cardDecision, say_this: `可读建议 ${suffix}`, why_now: "公开合成讨论的边界需要核对。", title: "核对付款恢复", event_type: "execution_gap", urgency: "medium", evidence_segment_ids: ["segment-1"], evidence_quote: "付款边界尚待确认", proposal_type: "professional_proposal", supporting_facts: [{ text: "付款边界尚待确认", source_ref: "segment-1" }] };
    return { meeting_id: "meeting-1", title: "公开合成运行语义", last_seq: 20, live_analysis_profile: "participation", segments: realSnapshot().segments, suggestions: [], current_topic: { ...provenance, id: "payment-topic", text: "付款恢复边界", status: "active" }, coach_intervention: card, coach_decision: cardDecision,
      coach_history: [{ ...card, history_id: `history-${suffix}`, created_at_ms: Date.now() }],
      runtime: { phase: "live", ai: { state: "active", capabilities: { proactive_suggestions: { state: "paused", label: "自动建议已关闭", reason: "disabled_by_meeting_policy", detail: "仍可主动提问、比较方案或组织回应；结果以本次任务状态为准。" }, discussion_state: { state: decision === "failed" ? "paused" : decision === "running" ? "busy" : "idle", decision, error_class: decision === "failed" ? "evidence_rejected" : null, label: "不可信的状态标签", input_transcript_seq: input, last_semantic_seq: understood } } } } };
  }
  it("keeps an explicit successful card and three deliberate entries while only automatic suggestions are off", async () => {
    const { api, transport } = dependencies(); const capture = microphoneController();
    const fetcher = wire(api, () => snapshot("succeeded", 2, 2));
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
    expect(await screen.findByTestId("follow-up-card")).toHaveTextContent("可读建议 existing");
    expect(screen.getByText("自动建议已关闭")).toBeVisible();
    expect(screen.queryByText("实时教练已关闭")).not.toBeInTheDocument();
    for (const label of ["我可以问什么", "还有什么方案", "帮我组织回应"]) expect(screen.getByRole("button", { name: label })).toBeEnabled();
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "我可以问什么" }));
    await screen.findByText("我可以问什么 · 正在结合当前讨论分析");
    const posts = fetcher.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(posts).toHaveLength(1); expect(posts[0][0]).toBe("/v2/meetings/meeting-1/coach/request");
    expect(JSON.parse(String(posts[0][1]?.body))).toMatchObject({ intent: "ask_question" });
    expect(capture.start).not.toHaveBeenCalled();
  });
  it.each(["not_started", "pending", "running", "failed"])("cautions about new unprocessed discussion in %s without invalidating a readable publication", async (phase) => {
    const { api, transport } = dependencies(); const capture = microphoneController();
    const fetcher = wire(api, () => snapshot(phase));
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
    const card = await screen.findByTestId("follow-up-card");
    expect(screen.getByRole("status", { name: "当前讨论的理解状态" })).toHaveTextContent("有新的讨论尚未理解；请核对已生成的建议是否仍适用。");
    if (phase === "not_started") expect(screen.getByRole("status", { name: "当前讨论的理解状态" })).toHaveTextContent("等待下一轮讨论理解");
    expect(screen.queryByText(/等待足够/)).not.toBeInTheDocument();
    expect(screen.getByText("最近已理解的话题：付款恢复边界")).toBeVisible();
    expect(card).toHaveTextContent("可读建议 existing");
    expect(card).toHaveAttribute("data-valid-until-ms");
    expect(card).toHaveAttribute("data-ui-render-job-id", "presentation-existing");
    expect(screen.queryByTestId("historical-contribution-card")).not.toBeInTheDocument();
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
    expect(capture.start).not.toHaveBeenCalled();
  });
  it.each([[2, 2], [3, null], [3.5, 2], [3, 0]])("does not infer semantic lag from equal, absent, invalid or initial cursors %s/%s", async (input, understood) => {
    const { api, transport } = dependencies(); const fetcher = wire(api, () => snapshot("not_started", input, understood));
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={microphoneController()} />);
    await screen.findByTestId("follow-up-card");
    expect(screen.queryByText(/有新的讨论尚未理解/)).not.toBeInTheDocument();
    expect(screen.getByText("正在讨论：付款恢复边界")).toBeVisible();
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
  });
  it("does not label a fresh deliberate card old just because the independent understanding cursor lags", async () => {
    const { api, transport } = dependencies(); wire(api, () => snapshot("pending", 3, 2, "new-manual"));
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={microphoneController()} />);
    const card = await screen.findByTestId("follow-up-card");
    expect(card).toHaveTextContent("可读建议 new-manual");
    expect(card).not.toHaveTextContent(/上一轮建议|旧建议|已过期|已失效/);
    expect(screen.getByRole("status", { name: "当前讨论的理解状态" })).toHaveTextContent("请核对已生成的建议是否仍适用");
  });
  it("does not claim a visible suggestion exists when new discussion arrives before any publication", async () => {
    const { api, transport } = dependencies(); const capture = microphoneController();
    const unprocessed = { ...snapshot("not_started"), coach_intervention: null, coach_decision: null, coach_history: [] };
    const fetcher = wire(api, () => unprocessed);
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
    const understanding = await screen.findByRole("status", { name: "当前讨论的理解状态" });
    expect(understanding).toHaveTextContent("有新的讨论尚未理解；请核对已生成的建议是否仍适用。");
    expect(understanding).not.toHaveTextContent(/下方是|已生成新的建议/);
    expect(screen.queryByTestId("follow-up-card")).not.toBeInTheDocument();
    expect(screen.queryByTestId("historical-contribution-card")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "我可以问什么" })).toBeEnabled();
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
    expect(capture.start).not.toHaveBeenCalled();
  });
  it("does not turn a failed explicit request into success or normal silence when automatic suggestions are off", async () => {
    const { api, transport } = dependencies();
    const failed = { ...snapshot("succeeded", 2, 2), coach_intervention: null,
      coach_decision: { job_id: "failed-manual", decision_id: "failed-decision", origin: "pi", status: "failed", analysis_kind: "participation", prompt_profile: "participation", trigger_type: "user_request" } };
    const fetcher = wire(api, () => failed);
    render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={microphoneController()} />);
    expect(await screen.findByRole("status", { name: "当前会议的 Pi 状态" })).toHaveTextContent("本次建议未完成，可重试");
    expect(screen.getByRole("status", { name: "当前会议的 Pi 状态" })).not.toHaveTextContent(/保持静默|已生成/);
    expect(screen.queryByTestId("follow-up-card")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "我可以问什么" })).toBeEnabled();
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
  });
  it("clears only the lag caution when understanding catches up and keeps the reader until an explicit switch", async () => {
    vi.useFakeTimers();
    const { api, transport } = dependencies(); const capture = microphoneController(); let caughtUp = false;
    const fetcher = wire(api, () => snapshot(caughtUp ? "succeeded" : "running", 3, caughtUp ? 3 : 2, caughtUp ? "new" : "existing"));
    const view = render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport} microphoneController={capture} />);
    try {
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      fireEvent.mouseDown(screen.getByText("已知条件与待核实假设"));
      fireEvent.click(screen.getByText("已知条件与待核实假设"));
      expect(screen.getByTestId("follow-up-card")).toHaveTextContent("可读建议 existing");
      caughtUp = true; await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(screen.queryByText(/有新的讨论尚未理解/)).not.toBeInTheDocument();
      expect(screen.getByText("正在讨论：付款恢复边界")).toBeVisible();
      expect(screen.getByTestId("follow-up-card")).toHaveTextContent("可读建议 existing");
      fireEvent.click(screen.getByRole("button", { name: "有新建议，查看最新" }));
      expect(screen.getByTestId("follow-up-card")).toHaveTextContent("可读建议 new");
      expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
      expect(capture.start).not.toHaveBeenCalled();
    } finally { view.unmount(); vi.useRealTimers(); }
  });
});

it("keeps the recording warning visible when the workbench advances to review", async () => {
  const { api, transport } = dependencies();
  vi.mocked(api.getSnapshot).mockResolvedValue({
    ...realSnapshot(), activePartial: null, runtime: { ...realSnapshot().runtime, phase: "ended" },
  });
  const warning = "已确认保存时长：00:04。可能缺失区间：00:04–00:06。请回放。";
  render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport}
    microphoneController={microphoneController({ phase: "ended", captureMeetingId: "meeting-1", recordingWarning: warning })} />);
  expect(await screen.findByRole("button", { name: /采集健康：会议已结束；录音待核对/ })).toBeVisible();
  expect(screen.getByText(warning)).toBeVisible();
});


it("delivery P0 reuses the original meeting ID on an unknown create outcome", async () => {
  const { api, transport } = dependencies();
  const user = userEvent.setup();
  const create = vi.fn().mockReturnValueOnce("new-attempt-1").mockReturnValue("new-attempt-2");
  const back = vi.fn();
  vi.mocked(api.createMeeting).mockRejectedValue(new TypeError("Failed to fetch"));
  const props = { meetingId: null, api, transport, onCreateMeeting: create, onBackToMeetings: back };
  const initial = render(<LiveMeetingWorkbench {...props} />);
  await confirmMeetingPreflight(user);
  await waitFor(() => expect(back).toHaveBeenCalledOnce());
  initial.unmount();
  render(<LiveMeetingWorkbench {...props} />);
  await confirmMeetingPreflight(user);
  await waitFor(() => expect(api.createMeeting).toHaveBeenCalledTimes(2));
  expect(vi.mocked(api.createMeeting).mock.calls.map(([id]) => id)).toEqual(["new-attempt-1", "new-attempt-1"]);
  sessionStorage.clear();
});

it("delivery P0 replays a lost upload response with one idempotency key", async () => {
  const { HttpMeetingApi } = await import("../../api/client");
  const { api, transport } = dependencies();
  const real = Object.assign(new HttpMeetingApi(), api);
  real.importRecording = HttpMeetingApi.prototype.importRecording;
  const previous = globalThis.fetch;
  const keys: (string | null)[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    if (!String(url).endsWith("/import-audio")) return previous(url, init);
    keys.push(new Headers(init?.headers).get("Idempotency-Key"));
    throw new TypeError("Failed to fetch");
  }));
  const user = userEvent.setup();
  render(<LiveMeetingWorkbench meetingId={null} api={real} transport={transport} />);
  await user.click(screen.getByRole("button", { name: "导入录音" }));
  await user.upload(screen.getByLabelText("选择要导入的录音文件"), new File(["test"], "lost.wav"));
  for (const count of [1, 2]) {
    await user.click(screen.getByRole("button", { name: "开始导入" }));
    await waitFor(() => expect(keys).toHaveLength(count));
  }
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  sessionStorage.clear();
});

it("prefers a whole-meeting recording receipt over a reconnecting socket estimate", async () => {
  const { api, transport } = dependencies();
  const snapshot = realSnapshot();
  vi.mocked(api.getSnapshot).mockResolvedValue({
    ...snapshot, activePartial: null, runtime: { ...snapshot.runtime, phase: "ended" },
    audio: { ...snapshot.audio, status: "partial_failure", durationMs: 6000 },
    diagnostics: { ...snapshot.diagnostics,
      recording_integrity: { confirmed_duration_ms: 6000, gaps: [{ start_ms: 3000, end_ms: null }] },
    },
  });
  render(<LiveMeetingWorkbench meetingId="meeting-1" api={api} transport={transport}
    microphoneController={microphoneController({ phase: "ended", captureMeetingId: "meeting-1",
      recordingWarning: "已确认保存时长：00:02，待核对" })} />);
  expect(await screen.findByText(/已确认保存时长：00:06.*00:03–结束时间待核对/)).toBeVisible();
  expect(screen.queryByText(/已确认保存时长：00:02/)).toBeNull();
});
