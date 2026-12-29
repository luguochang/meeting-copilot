import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MeetingPreflightDialog } from "./MeetingPreflightDialog";
import type { MemoryApi } from "../../api/memory";
import type { KnowledgeApi } from "../../api/knowledge";
import type { ProjectOutcomesApi } from "../../api/projectOutcomes";
import type { MaterialsApi, MaterialSet } from "../../api/materials";
import { materialDraftPointerKey, rememberMaterialDraft } from "./materialDraftPointer";
import { correctionCapabilityFixture, requestedCorrectionMode } from "../../test/correctionCapabilityFixture";

class FakeAnalyser {
  fftSize = 1_024;

  getFloatTimeDomainData(values: Float32Array) {
    values.fill(FakeProbeAudioContext.sampleValue);
  }
}

class FakeProbeAudioContext {
  static sampleValue = 0.05;
  static resumePending = false;
  static closePending = false;
  readonly analyser = new FakeAnalyser();
  get state(): AudioContextState {
    return FakeProbeAudioContext.resumePending ? "suspended" : "running";
  }
  resume = vi.fn(() => FakeProbeAudioContext.resumePending
    ? new Promise<void>(() => {})
    : Promise.resolve());
  close = vi.fn(() => FakeProbeAudioContext.closePending
    ? new Promise<void>(() => {})
    : Promise.resolve());
  createAnalyser = vi.fn(() => this.analyser as unknown as AnalyserNode);
  createMediaStreamSource = vi.fn(() => ({ connect: vi.fn() }) as unknown as MediaStreamAudioSourceNode);
}

const stopTrack = vi.fn();

async function finishBrowserProbe() {
  await act(async () => {
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(2_600);
  });
}

async function completeBrowserProbe() {
  vi.useFakeTimers();
  fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));
  await finishBrowserProbe();
  vi.useRealTimers();
  expect(screen.getByText("正常收到声音，麦克风可用")).toBeVisible();
}


function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const realtimeProviderEvidence = {
  operational: true,
  realtime_ready: true,
  probe_latency_ms: 120,
  probe_usage: {
    prompt_tokens: 7,
    completion_tokens: 2,
    total_tokens: 9,
  },
  realtime_cutoff_ms: 2_500,
};

const slowProviderEvidence = {
  ...realtimeProviderEvidence,
  realtime_ready: false,
  probe_latency_ms: 3_000,
};

describe("MeetingPreflightDialog", () => {
  beforeEach(() => {
    delete window.__TAURI__;
    delete window.__TAURI_INTERNALS__;
    FakeProbeAudioContext.sampleValue = 0.05;
    FakeProbeAudioContext.resumePending = false;
    FakeProbeAudioContext.closePending = false;
    stopTrack.mockReset();
    vi.stubGlobal("AudioContext", FakeProbeAudioContext);
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/v2/knowledge/projects/project/briefing")) return Promise.resolve(response({
        project: { id: "project", name: "会前项目" }, confirmed_decisions: [],
        latest_meeting: { meeting_id: "previous", title: "预算评审", summary_text: "先落实人员再发布。" },
        open_action_items: [1, 2, 3, 4].map((id) => ({ id, text: `清单 ${id}`, owner: "小王", deadline: "本周五" })),
        key_documents: [{ title: "发布计划" }], document_count: 7, needs_review_count: 2,
      }));
      if (url.startsWith("/providers/asr/correction-capability?")) return Promise.resolve(response(correctionCapabilityFixture(requestedCorrectionMode(url))));
      if (url.endsWith("/v2/storage/preflight")) {
        return Promise.resolve(response({
          allowed: true,
          writable_capacity_bytes: 4 * 1024 ** 3,
          estimated_meeting_bytes: 110 * 1024 ** 2,
        }));
      }
      if (url.endsWith("/providers/status")) {
        return Promise.resolve(response({
          configured: true,
          runtime_synced: true,
          probe_status: "succeeded",
          model: "gpt-5.5",
          ...realtimeProviderEvidence,
        }));
      }
      return Promise.resolve(response({
        llm: {
          configured: true,
          provider: "relay",
          model: "gpt-5.5",
          ...realtimeProviderEvidence,
        },
        asr: { realtime_asr_available: true, realtime_providers: ["funasr_realtime"] },
        cost_policy: { remote_asr_default_enabled: false, raw_audio_uploaded_by_default: false },
      }));
    }));
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        enumerateDevices: vi.fn().mockResolvedValue([
          { kind: "audioinput", deviceId: "mic-1", label: "MacBook Microphone", groupId: "group-1", toJSON: () => ({}) },
        ]),
        getUserMedia: vi.fn().mockResolvedValue({
          getAudioTracks: () => [{ readyState: "live" }],
          getTracks: () => [{ stop: stopTrack }],
        }),
      },
    });
  });

  afterEach(() => {
    window.localStorage.removeItem("talktrace.recording_notice_ack");
    vi.useRealTimers();
    delete window.__TAURI__;
    delete window.__TAURI_INTERNALS__;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("keeps mic-only start available when the display API is missing", async () => {
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "麦克风 + 电脑声音" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "仅麦克风" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/当前浏览器不支持共享电脑声音/)).toBeVisible();
    await waitFor(() => expect(screen.getByRole("button", { name: "检查麦克风" })).toBeEnabled());
  });

  it("requests sharing inside the click and retries mic-only without creating a cancelled meeting", async () => {
    const share = vi.fn().mockRejectedValue(new DOMException("cancel", "NotAllowedError"));
    Object.assign(navigator.mediaDevices, { getDisplayMedia: share });
    const onStart = vi.fn();
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);
    fireEvent.click(screen.getByRole("button", { name: "麦克风 + 电脑声音" }));
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    const submit = screen.getByRole("button", { name: "开始会议" });
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(submit);
    expect(share).toHaveBeenCalledOnce();
    expect(await screen.findByText(/已取消或无法共享/)).toBeVisible();
    expect(onStart).not.toHaveBeenCalled();
    expect(stopTrack).toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "仅麦克风" }));
    expect(screen.queryByText(/已取消或无法共享/)).not.toBeInTheDocument();
    await completeBrowserProbe();
    fireEvent.click(submit);
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    expect(share).toHaveBeenCalledOnce();
  });

  function setupDisplay() {
    const track = () => Object.assign(new EventTarget(), { stop: vi.fn(), readyState: "live" });
    const video = track();
    const audio = track();
    const display = { getAudioTracks: () => [audio], getVideoTracks: () => [video], getTracks: () => [audio, video] };
    const share = vi.fn().mockResolvedValue(display);
    Object.assign(navigator.mediaDevices, { getDisplayMedia: share });
    return { display, video, audio, share };
  }

  async function dualPreview() {
    const display = setupDisplay();
    const mic = { label: "授权后的实际耳麦", readyState: "live", stop: vi.fn(), getSettings: () => ({ deviceId: "mic-1" }) };
    const microphone = { getTracks: () => [mic], getAudioTracks: () => [mic] };
    vi.mocked(navigator.mediaDevices.getUserMedia).mockResolvedValueOnce(microphone as unknown as MediaStream);
    const levels = { display: 0.05, mic: 0 };
    vi.stubGlobal("AudioContext", class {
      state = "running";
      close = async () => {};
      createAnalyser() { return {}; }
      createMediaStreamSource(source: unknown) {
        return { connect(analyser: AnalyserNode) {
          analyser.getFloatTimeDomainData = (samples) => { samples.fill(source === microphone ? levels.mic : levels.display); };
        } };
      }
    });
    const onStart = vi.fn();
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");
    vi.mocked(navigator.mediaDevices.enumerateDevices).mockResolvedValueOnce([
      { kind: "audioinput", deviceId: "mic-1", label: "默认输入" },
      { kind: "audioinput", deviceId: "mic-2", label: "外接话筒" },
    ] as MediaDeviceInfo[]);
    fireEvent.click(screen.getByRole("button", { name: "麦克风 + 电脑声音" }));
    fireEvent.click(screen.getByRole("button", { name: "共享并检查" }));
    await screen.findByRole("button", { name: "停止检查" });
    return { ...display, mic, levels, onStart };
  }

  it("checks the microphone independently of loud computer audio, without gating start", async () => {
    const { levels, share, onStart } = await dualPreview();
    expect(screen.getByText(/麦克风暂无声音.*说句话/)).toBeVisible();
    expect(screen.queryByText(/开始会议将沿用/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    const start = screen.getByRole("button", { name: "开始会议" });
    expect(start).toBeEnabled();
    levels.mic = 0.0005;
    expect(await screen.findByText(/麦克风声音过低/)).toBeVisible();
    levels.mic = 0.04;
    expect(await screen.findByText(/已收到麦克风和电脑声音/)).toBeVisible();
    fireEvent.click(start);
    await waitFor(() => expect(onStart).toHaveBeenCalledOnce());
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce();
    expect(share).toHaveBeenCalledOnce();
  });

  it("shows the granted track label and refreshes devices without reacquiring either stream", async () => {
    const { audio, video, mic, share, onStart } = await dualPreview();
    const device = screen.getByRole("combobox", { name: "输入设备" });
    expect(device).toHaveDisplayValue("授权后的实际耳麦");
    await screen.findByRole("option", { name: "外接话筒" });
    fireEvent.change(device, { target: { value: "mic-2" } });
    for (const track of [audio, video, mic]) expect(track.stop).toHaveBeenCalledOnce();
    expect(device).toHaveDisplayValue("外接话筒");
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce();
    expect(share).toHaveBeenCalledOnce();
    expect(onStart).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "共享并检查" }));
    await screen.findByRole("button", { name: "停止检查" });
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenLastCalledWith(expect.objectContaining({
      audio: expect.objectContaining({ deviceId: { exact: "mic-2" } }),
    }));
  });

  it("previews just the shared source and transfers the same grant without opening a microphone", async () => {
    const { display, video, audio, share } = setupDisplay();
    const onStart = vi.fn(async (preparation, _, capture) => {
      expect(preparation).toMatchObject({ inputSource: "microphone", inputDeviceId: null, inputDeviceName: "电脑声音" });
      expect(capture.take()).toEqual({ microphone: null, display });
    });
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);
    fireEvent.click(screen.getByRole("button", { name: "仅电脑声音" }));
    expect(screen.queryByRole("button", { name: "检查麦克风" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "共享并检查" }));
    expect(await screen.findByText(/已收到电脑声音/)).toBeVisible();
    expect(onStart).not.toHaveBeenCalled();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    const start = screen.getByRole("button", { name: "开始会议" });
    await waitFor(() => expect(start).toBeEnabled());
    fireEvent.click(start);
    await waitFor(() => expect(onStart).toHaveBeenCalledOnce());
    expect(share).toHaveBeenCalledOnce();
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    expect(video.stop).not.toHaveBeenCalled();
    expect(audio.stop).not.toHaveBeenCalled();
  });

  it.each(["switch", "stop", "ended", "close"] as const)("releases the preview on %s without creating a meeting", async (action) => {
    const { audio, video } = setupDisplay();
    const onStart = vi.fn();
    FakeProbeAudioContext.sampleValue = 0;
    const view = render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");
    fireEvent.click(screen.getByRole("button", { name: "麦克风 + 电脑声音" }));
    fireEvent.click(screen.getByRole("button", { name: "共享并检查" }));
    expect(await screen.findByText(/暂未检测到电脑声音/)).toBeVisible();
    expect(screen.getAllByText("安静")).toHaveLength(2);
    if (action === "ended") {
      act(() => { audio.dispatchEvent(new Event("ended")); });
      expect(screen.getByText(/共享已停止/)).toBeVisible();
    } else if (action === "close") view.unmount();
    else fireEvent.click(screen.getByRole("button", { name: action === "switch" ? "仅麦克风" : "停止检查" }));
    for (const stop of [stopTrack, video.stop, audio.stop]) expect(stop).toHaveBeenCalledOnce();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("collects consent, device and a trimmed optional name before start", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);

    fireEvent.click(screen.getByText("运行详情"));
    expect(await screen.findByText("本地中文实时识别可用")).toBeVisible();
    expect(screen.getByText("AI 已连接 · gpt-5.5")).toBeVisible();
    expect(screen.getByText("本地可写 4.0 GB · 本场预计 110 MB")).toBeVisible();
    fireEvent.change(screen.getByLabelText(/会议名称/), { target: { value: "  客户回访  " } });
    await completeBrowserProbe();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));

    await waitFor(() => expect(onStart).toHaveBeenCalledWith({
      hotwords: [],
      title: "客户回访",
      inputSource: "microphone",
      inputDeviceId: "mic-1",
      inputDeviceName: "MacBook Microphone",
      noticeAcknowledged: true,
      liveAnalysisProfile: "participation",
      correctionMode: "llm_only",
    }));
  });
  it("starts without a topic, role or materials using participation by default", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");
    expect(screen.getByLabelText(/会议名称/)).toHaveValue("");
    for (const field of ["本场主要帮助", "帮助我参与讨论", "优先回答听到的问题", "教练技能包", "我的角色",
      "会议目标", "重点关注", "整理格式", "主动建议", "本次会议技术词", "会前准备", "转写设置", "刷新会前简报"]) {
      expect(screen.queryByText(new RegExp(field))).not.toBeInTheDocument();
    }
    await completeBrowserProbe(); fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));
    await waitFor(() => expect(onStart).toHaveBeenCalledWith(expect.objectContaining({ liveAnalysisProfile: "participation", hotwords: [] })));
    expect(onStart.mock.calls[0][0]).not.toHaveProperty("meetingGoal");
    expect(onStart.mock.calls[0][0]).not.toHaveProperty("participantRole");
  });
  it("keeps a saved answering profile when the title changes without exposing the legacy form", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<MeetingPreflightDialog open busy={false} initialLiveAnalysisProfile="legacy" onCancel={vi.fn()} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");
    fireEvent.change(screen.getByLabelText(/会议名称/), { target: { value: "确认订单边界" } });
    await completeBrowserProbe();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));
    await waitFor(() => expect(onStart).toHaveBeenCalledWith(expect.objectContaining({ liveAnalysisProfile: "legacy", title: "确认订单边界" })));
  });
  it("keeps the locked profile invisible once the meeting has audio without blocking other edits", async () => {
    render(<MeetingPreflightDialog open busy={false} initialLiveAnalysisProfile="legacy" liveAnalysisProfileLocked onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");
    expect(screen.queryByRole("radio", { name: "优先回答听到的问题" })).not.toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "帮助我参与讨论" })).not.toBeInTheDocument();
    expect(screen.getByLabelText(/会议名称/)).toBeEnabled();
  });
  it("waits for a persisted draft read before start and keeps the receipt when preflight is cancelled", async () => {
    const draft: MaterialSet = { id: "prepared-materials", state: "draft", meeting_id: null, revision: 8, context_revision: 0 };
    rememberMaterialDraft(window.location.origin, draft.id); sessionStorage.clear();
    let finish!: (value: { material_set: MaterialSet; attachments: [] }) => void;
    const materialsApi = { get: vi.fn(() => new Promise((resolve) => { finish = resolve; })), create: vi.fn(), forMeeting: vi.fn() } as unknown as MaterialsApi;
    const changed = vi.fn(); const onStart = vi.fn(); const onCancel = vi.fn();
    const rendered = render(<MeetingPreflightDialog open busy={false} materialsApi={materialsApi} onMaterialSetChange={changed} onCancel={onCancel} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");
    await completeBrowserProbe(); fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    expect(screen.getByRole("button", { name: "开始会议" })).toBeDisabled();
    expect(screen.getByText("等待会前资料恢复")).toBeVisible();
    expect(materialsApi.create).not.toHaveBeenCalled(); expect(materialsApi.forMeeting).not.toHaveBeenCalled();
    await act(async () => { finish({ material_set: draft, attachments: [] }); });
    await waitFor(() => expect(screen.getByRole("button", { name: "开始会议" })).toBeEnabled());
    expect(changed).toHaveBeenCalledWith(draft);
    fireEvent.click(screen.getByRole("button", { name: "取消" })); expect(onCancel).toHaveBeenCalledOnce(); expect(onStart).not.toHaveBeenCalled();
    rendered.unmount();
    expect(window.localStorage.getItem(materialDraftPointerKey(window.location.origin))).toContain(draft.id);
    window.localStorage.removeItem(materialDraftPointerKey(window.location.origin)); sessionStorage.clear();
  });
  it("shows the selected project brief before creating a meeting without any extra AI probe", async () => {
    const onStart = vi.fn();
    const knowledgeApi = { listProjects: vi.fn().mockResolvedValue({ items: [{ id: "project", name: "会前项目", archivedAtMs: null }], hasMore: false, nextCursor: null }), listFolders: vi.fn().mockResolvedValue({ items: [], hasMore: false, nextCursor: null }) } as unknown as KnowledgeApi;
    const projectApi = { previewBrief: vi.fn().mockResolvedValue({ projectId: "project", projectName: "会前项目", revision: 12, folderId: null, documentIds: null, generatedAtMs: 1000, decisions: [{ id: "decision", projectId: "project", type: "decision", text: "上次已确认需法务审核", status: "active", owner: null, due: null, sourceRefs: [], revision: 1 }], unfinishedTasks: [], openQuestions: [], needsReview: [], needsReviewDocuments: [], truncated: false }) } as unknown as ProjectOutcomesApi;
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} knowledgeApi={knowledgeApi} projectApi={projectApi} />);
    await screen.findByRole("option", { name: "会前项目" }); fireEvent.change(screen.getByLabelText("会议资料项目"), { target: { value: "project" } });
    expect(screen.queryByText("刷新会前简报")).not.toBeInTheDocument();
    const briefing = await screen.findByRole("region", { name: "项目背景与上次遗留" });
    await waitFor(() => expect(briefing).toHaveTextContent("上次会议 · 预算评审"));
    expect(briefing).toHaveTextContent("先落实人员再发布。");
    expect(briefing).toHaveTextContent("清单 3小王 · 截止 本周五");
    expect(briefing).not.toHaveTextContent("清单 4");
    expect(briefing).toHaveTextContent("已确认核心资料 1 份");
    expect(briefing).toHaveTextContent("2 份待复核");
    fireEvent.change(screen.getByLabelText("会议资料项目"), { target: { value: "" } });
    expect(briefing).not.toBeInTheDocument();
    expect(projectApi.previewBrief).not.toHaveBeenCalled();
    expect(onStart).not.toHaveBeenCalled(); expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes("/providers/llm/probe"))).toBe(false);
  });
  it("inherits confirmed defaults without the legacy policy and scene form", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    const memoryApi = { preview: vi.fn().mockResolvedValue({ projectId: null, scene: "general", preferences: { suggestion_policy: "off" }, sources: [{ id: "global-pref", scope: "global", scene: "", revision: 1 }] }) } as unknown as MemoryApi;
    render(<MeetingPreflightDialog open busy={false} memoryApi={memoryApi} onCancel={vi.fn()} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");
    expect(screen.queryByRole("combobox", { name: /^主动建议/ })).not.toBeInTheDocument();
    expect(memoryApi.preview).toHaveBeenCalledOnce();
    await completeBrowserProbe();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));
    await waitFor(() => expect(onStart).toHaveBeenCalledWith(expect.objectContaining({ proactiveSuggestionPolicy: "off" })));
  });
  it("starts with the current policy when an optional preference lookup is slow", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    const memoryApi = { preview: vi.fn().mockReturnValue(new Promise(() => undefined)) } as unknown as MemoryApi;
    render(<MeetingPreflightDialog open busy={false} memoryApi={memoryApi} onCancel={vi.fn()} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");
    await completeBrowserProbe();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));
    expect(onStart).toHaveBeenCalledOnce();
  });

  it("remembers recording consent on reopening and honors revocation before another meeting", async () => {
    const renderDialog = () => render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    const consent = () => screen.getByLabelText("我已告知参会者并确认可以录音");
    const first = renderDialog();
    await screen.findByText("本地中文实时识别可用");
    expect(consent()).not.toBeChecked();
    fireEvent.click(consent());
    first.unmount();
    const second = renderDialog();
    await screen.findByText("本地中文实时识别可用");
    expect(consent()).toBeChecked();
    expect(screen.getByRole("button", { name: "开始会议" })).toBeEnabled();
    fireEvent.click(consent());
    expect(screen.getByRole("button", { name: "开始会议" })).toBeDisabled();
    second.unmount();
    renderDialog();
    await screen.findByText("本地中文实时识别可用");
    expect(consent()).not.toBeChecked();
  });

  it("keeps system audio hidden in the Web runtime", async () => {
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    fireEvent.click(screen.getByText("运行详情"));
    expect(await screen.findByText("本地中文实时识别可用")).toBeVisible();
    expect(screen.queryByRole("radiogroup", { name: "会议声音来源" })).not.toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "系统音频" })).not.toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "双轨" })).not.toBeInTheDocument();
  });

  it("offers dual-track only when the packaged Tauri capability is available", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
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

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);

    const dualTrack = await screen.findByRole("radio", { name: "双轨" });
    fireEvent.click(dualTrack);
    expect(dualTrack).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText("同时采集麦克风和系统音频；任一轨失败都会中止本次采集。")).toBeVisible();

    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));

    await waitFor(() => expect(onStart).toHaveBeenCalledWith({
      hotwords: [],
      inputSource: "dual_track",
      inputDeviceId: null,
      inputDeviceName: "麦克风 + 系统音频",
      correctionMode: "llm_only",
      liveAnalysisProfile: "participation",
      noticeAcknowledged: true,
    }));
    expect(invokeMock).toHaveBeenCalledWith("dual_track_adapter_status", undefined);
  });

  it("hides dual-track when the Tauri command or either native helper is unavailable", async () => {
    const invokeMock = vi.fn(async (command: string, args?: Record<string, unknown>) => {
      void args;
      if (command === "dual_track_adapter_status") {
        return {
          command_status: "partial",
          status: "not_recording",
          requested_mode: "dual_track",
          active_mode: "none",
          active_track_count: 0,
          microphone: { command_status: "ok", status: "not_started", helper_present: true, captures_audio: false, errors: [] },
          system_audio: { command_status: "blocked", status: "error", helper_present: false, captures_audio: false, errors: ["helper missing"] },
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

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    fireEvent.click(screen.getByText("运行详情"));
    expect(await screen.findByText("本地中文实时识别可用")).toBeVisible();
    await waitFor(() => expect(invokeMock).toHaveBeenCalledWith("dual_track_adapter_status", undefined));
    expect(screen.queryByRole("radio", { name: "双轨" })).not.toBeInTheDocument();
  });

  it("checks packaged system audio availability and saves the selected source", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    const invokeMock = vi.fn(async (command: string, args?: Record<string, unknown>) => {
      if (command === "windows_audio_devices") {
        return {
          devices: [{
            endpoint_id: args?.flow === "render_loopback" ? "wasapi-render-1" : "wasapi-mic-1",
            display_name: args?.flow === "render_loopback" ? "Speakers (USB)" : "Microphone (USB)",
            is_default: true,
          }],
        };
      }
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

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);
    expect(await screen.findByRole("radiogroup", { name: "会议声音来源" })).toBeVisible();
    expect(screen.getByRole("radio", { name: "麦克风" })).toHaveAttribute("aria-checked", "true");

    fireEvent.click(screen.getByRole("radio", { name: "系统音频" }));

    await waitFor(() => expect(invokeMock).toHaveBeenCalledWith("system_audio_adapter_prepare", undefined));
    expect(screen.getByRole("radio", { name: "系统音频" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText("将采集本机播放的会议声音，不会同时启动麦克风。")).toBeVisible();
    expect(screen.getByRole("combobox", { name: "系统音频设备" })).toHaveValue("wasapi-render-1");
    expect(screen.getByText("Windows 将从所选播放设备的 WASAPI loopback 采集声音。")).toBeVisible();
    expect(screen.queryByLabelText("系统音频启动检查项")).not.toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));

    await waitFor(() => expect(onStart).toHaveBeenCalledWith({
      hotwords: [],
      inputSource: "system_audio",
      inputDeviceId: "wasapi-render-1",
      inputDeviceName: "Speakers (USB)",
      correctionMode: "llm_only",
      liveAnalysisProfile: "participation",
      noticeAcknowledged: true,
    }));
    expect(invokeMock.mock.calls.map(([command]) => command)).toEqual([
      "provider_config_status",
      "windows_audio_devices",
      "windows_audio_devices",
      "dual_track_adapter_status",
      "system_audio_adapter_prepare",
    ]);
  });

  it("keeps microphone selected when packaged system audio is unavailable", async () => {
    const invokeMock = vi.fn(async (command: string, args?: Record<string, unknown>) => {
      void args;
      if (command !== "system_audio_adapter_prepare") {
        throw new Error(`unexpected command: ${command}`);
      }
      return {
        command_status: "blocked",
        status: "error",
        source: "system_audio",
        helper_present: false,
        captures_audio: false,
        fallback_source: null,
        errors: ["native helper missing"],
      };
    });
    window.__TAURI__ = {
      core: {
        invoke: <T,>(command: string, args?: Record<string, unknown>) => (
          invokeMock(command, args) as Promise<T>
        ),
      },
    };
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");

    fireEvent.click(screen.getByRole("radio", { name: "系统音频" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("系统音频采集不可用");
    expect(screen.getByRole("radio", { name: "麦克风" })).toHaveAttribute("aria-checked", "true");
    expect(invokeMock).toHaveBeenCalledWith("system_audio_adapter_prepare", undefined);
  });

  it("keeps the dialog open and shows an explicit capture startup failure", async () => {
    const onStart = vi.fn().mockRejectedValue(new Error("系统音频未收到 PCM 数据，已阻止开始会议"));
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");

    await completeBrowserProbe();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("系统音频未收到 PCM 数据，已阻止开始会议");
    expect(screen.getByRole("dialog", { name: "准备开始会议" })).toBeVisible();
  });

  it("shows an actionable message when the page is connected to a stopped local service", async () => {
    vi.mocked(fetch).mockRejectedValue(new TypeError("Failed to fetch"));

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "无法连接本地会议服务，请确认当前页面地址对应的会议服务已启动后重试",
    );
    expect(screen.queryByText("正在检查本地服务")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "开始会议" })).toBeDisabled();
  });

  it("identifies a stale page served by an incompatible local service", async () => {
    vi.mocked(fetch).mockResolvedValue(response({}, 404));

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "当前页面连接的会议服务版本不匹配，请打开正在运行的本地会议服务后重试",
    );
    expect(screen.getByRole("button", { name: "开始会议" })).toBeDisabled();
  });

  it("checks the microphone and starts in one action after recording consent", async () => {
    const onStart = vi.fn();
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));
    await finishBrowserProbe();
    expect(onStart).toHaveBeenCalledOnce();
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce();
  });

  it("checks the browser microphone on explicit user action", async () => {
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();

    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));
    expect(screen.getByText(/等待麦克风权限：/)).toBeVisible();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(150);
    });
    expect(screen.getByText(/麦克风权限已通过，正在采样输入音量/)).toBeVisible();
    expect(screen.getByLabelText("输入音量 5.0%")).toHaveAttribute("data-probe-status", "checking");
    await finishBrowserProbe();

    expect(screen.getByText("正常收到声音，麦克风可用")).toBeVisible();
    expect(screen.getByLabelText("输入音量 5.0%")).toHaveAttribute("data-probe-status", "receiving_audio");
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledWith({
      audio: { deviceId: { exact: "mic-1" } },
      video: false,
    });
    expect(stopTrack).toHaveBeenCalledOnce();
  });

  it("can start with a silent but live microphone without asking the user to make noise", async () => {
    FakeProbeAudioContext.sampleValue = 0;
    const onStart = vi.fn();
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={onStart} />);
    await screen.findByText("本地中文实时识别可用");

    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));
    await finishBrowserProbe();

    expect(screen.getByLabelText("输入音量 0.0%")).toHaveAttribute("data-probe-status", "silent");
    expect(screen.getByText(/当前安静，可以开始录音/)).toBeVisible();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(screen.getByRole("button", { name: "开始会议" }));
    expect(onStart).toHaveBeenCalledOnce();
    expect(stopTrack).toHaveBeenCalledOnce();
  });

  it.each([
    ["NotAllowedError", "permission_denied", "麦克风权限被拒绝，请在系统或浏览器设置中允许访问"],
    ["NotFoundError", "no_device", "没有可用的麦克风设备"],
  ])("shows the browser %s failure from an explicit probe", async (name, probeStatus, expectedMessage) => {
    vi.mocked(navigator.mediaDevices.getUserMedia).mockRejectedValueOnce(new DOMException("failed", name));
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(expectedMessage);
    expect(screen.getByLabelText("检查后显示输入音量")).toHaveAttribute("data-probe-status", probeStatus);
  });

  it("对挂起的浏览器权限请求超时，并允许在同一弹窗直接重试", async () => {
    let resolveLateStream!: (stream: MediaStream) => void;
    vi.mocked(navigator.mediaDevices.getUserMedia).mockReturnValueOnce(
      new Promise<MediaStream>((resolve) => {
        resolveLateStream = resolve;
      }),
    );
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");

    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));
    expect(screen.getByText(/等待麦克风权限：/)).toBeVisible();
    expect(screen.getByLabelText("检查后显示输入音量")).toHaveTextContent("等待授权");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8_100);
    });

    expect(screen.getByRole("alert")).toHaveTextContent(
      "麦克风权限请求超时，请解锁设备或在浏览器设置中允许访问后重试",
    );
    expect(screen.getByLabelText("检查后显示输入音量")).toHaveAttribute("data-probe-status", "error");
    expect(screen.getByRole("button", { name: "检查麦克风" })).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));
    await finishBrowserProbe();
    expect(screen.getByText("正常收到声音，麦克风可用")).toBeVisible();
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2);

    const lateStop = vi.fn();
    await act(async () => {
      resolveLateStream({ getTracks: () => [{ stop: lateStop }] } as unknown as MediaStream);
      await Promise.resolve();
    });
    expect(lateStop).toHaveBeenCalledOnce();
    expect(stopTrack).toHaveBeenCalledOnce();
  });

  it("切换麦克风设备会取消旧设备的挂起检查并清空旧状态", async () => {
    vi.mocked(navigator.mediaDevices.enumerateDevices).mockResolvedValueOnce([
      { kind: "audioinput", deviceId: "mic-1", label: "MacBook Microphone", groupId: "group-1", toJSON: () => ({}) },
      { kind: "audioinput", deviceId: "mic-2", label: "USB Microphone", groupId: "group-2", toJSON: () => ({}) },
    ] as MediaDeviceInfo[]);
    let resolveOldStream!: (stream: MediaStream) => void;
    vi.mocked(navigator.mediaDevices.getUserMedia).mockReturnValueOnce(
      new Promise<MediaStream>((resolve) => {
        resolveOldStream = resolve;
      }),
    );
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");

    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));
    expect(screen.getByText(/等待麦克风权限：/)).toBeVisible();
    fireEvent.change(screen.getByRole("combobox", { name: "输入设备" }), {
      target: { value: "mic-2" },
    });

    expect(screen.queryByText(/等待麦克风权限：/)).not.toBeInTheDocument();
    expect(screen.getByLabelText("检查后显示输入音量")).toHaveAttribute("data-probe-status", "idle");
    expect(screen.getByLabelText("检查后显示输入音量")).toHaveTextContent("尚未检查");
    expect(screen.getByRole("button", { name: "检查麦克风" })).toBeEnabled();

    const oldStop = vi.fn();
    await act(async () => {
      resolveOldStream({ getTracks: () => [{ stop: oldStop }] } as unknown as MediaStream);
      await Promise.resolve();
    });
    expect(oldStop).toHaveBeenCalledOnce();
    expect(screen.queryByText("正常收到声音，麦克风可用")).not.toBeInTheDocument();
  });

  it("对挂起的 AudioContext 启动超时，避免权限成功后仍卡在采样中", async () => {
    FakeProbeAudioContext.resumePending = true;
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");

    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_600);
    });

    expect(screen.getByRole("alert")).toHaveTextContent(
      "麦克风音频上下文启动超时，请检查浏览器页面权限后重试",
    );
    expect(screen.getByLabelText("检查后显示输入音量")).toHaveAttribute("data-probe-status", "error");
    expect(stopTrack).toHaveBeenCalledOnce();
  });

  it("对挂起的 AudioContext 关闭操作超时，检查结果仍可返回", async () => {
    FakeProbeAudioContext.closePending = true;
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");

    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));
    await act(async () => {
      await Promise.resolve();
      await vi.advanceTimersByTimeAsync(3_100);
    });

    expect(screen.getByText("正常收到声音，麦克风可用")).toBeVisible();
    expect(screen.getByRole("button", { name: "重新检查" })).toBeEnabled();
    expect(stopTrack).toHaveBeenCalledOnce();
  });

  it("关闭弹窗会取消挂起的权限检查并停止迟到的流", async () => {
    let resolveLateStream!: (stream: MediaStream) => void;
    vi.mocked(navigator.mediaDevices.getUserMedia).mockReturnValueOnce(
      new Promise<MediaStream>((resolve) => {
        resolveLateStream = resolve;
      }),
    );
    const onCancel = vi.fn();
    const { rerender } = render(
      <MeetingPreflightDialog open busy={false} onCancel={onCancel} onStart={vi.fn()} />,
    );
    await screen.findByText("本地中文实时识别可用");

    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));
    expect(screen.getByText(/等待麦克风权限：/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(onCancel).toHaveBeenCalledOnce();
    rerender(<MeetingPreflightDialog open={false} busy={false} onCancel={onCancel} onStart={vi.fn()} />);

    await act(async () => {
      resolveLateStream({ getTracks: () => [{ stop: stopTrack }] } as unknown as MediaStream);
      await Promise.resolve();
    });
    expect(stopTrack).toHaveBeenCalledOnce();
  });

  it("treats a stream without a live audio track as no_device", async () => {
    vi.mocked(navigator.mediaDevices.getUserMedia).mockResolvedValueOnce({
      getAudioTracks: () => [],
      getTracks: () => [{ stop: stopTrack }],
    } as unknown as MediaStream);
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");

    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("没有可用的麦克风设备");
    expect(screen.getByLabelText("检查后显示输入音量")).toHaveAttribute("data-probe-status", "no_device");
    expect(stopTrack).toHaveBeenCalledOnce();
  });

  it("uses the dedicated native probe result instead of treating prepare as a microphone check", async () => {
    const invokeMock = vi.fn((command: string, args?: Record<string, unknown>) => {
      void args;
      if (command === "mic_adapter_probe") {
        return Promise.resolve({
          command_status: "ok",
          probe_status: "receiving_audio",
          sampled: true,
          rms: 0.04,
          peak_rms: 0.08,
          level: 0.48,
          duration_ms: 2_500,
          helper_present: true,
          errors: [],
        });
      }
      if (command === "mic_adapter_prepare") {
        return Promise.resolve({ command_status: "ok", helper_present: true });
      }
      return Promise.reject(new Error(`unexpected command: ${command}`));
    });
    window.__TAURI__ = {
      core: {
        invoke: <T,>(command: string, args?: Record<string, unknown>) => (
          invokeMock(command, args) as Promise<T>
        ),
      },
    };
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");
    expect(invokeMock).toHaveBeenCalledTimes(4);
    expect(invokeMock).toHaveBeenCalledWith("provider_config_status", undefined);
    expect(invokeMock).toHaveBeenCalledWith("dual_track_adapter_status", undefined);

    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));

    expect(await screen.findByText("正常收到声音，麦克风可用")).toBeVisible();
    expect(screen.getByLabelText("输入音量 4.0%")).toHaveAttribute("data-probe-status", "receiving_audio");
    expect(invokeMock).toHaveBeenCalledWith("mic_adapter_probe", undefined);
    expect(invokeMock).not.toHaveBeenCalledWith("mic_adapter_prepare", undefined);
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
  });

  it("does not treat helper presence as a completed native microphone sample", async () => {
    const invokeMock = vi.fn().mockResolvedValue({
      command_status: "ok",
      helper_present: true,
      errors: [],
    });
    window.__TAURI__ = {
      core: {
        invoke: <T,>(command: string, args?: Record<string, unknown>) => (
          invokeMock(command, args) as Promise<T>
        ),
      },
    };
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");

    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("麦克风检查失败");
    expect(screen.queryByText("正常收到声音，麦克风可用")).not.toBeInTheDocument();
    expect(invokeMock).toHaveBeenCalledWith("mic_adapter_probe", undefined);
  });

  it.each([
    ["silent", "当前安静，可以开始录音"],
    ["permission_denied", "麦克风权限被拒绝，请在系统设置中允许访问"],
    ["no_device", "没有可用的麦克风设备"],
  ])("shows native %s probe status", async (probeStatus, expectedMessage) => {
    const invokeMock = vi.fn().mockResolvedValue({
      command_status: probeStatus === "silent" ? "ok" : "blocked",
      probe_status: probeStatus,
      sampled: probeStatus === "silent",
      rms: 0,
      peak_rms: 0,
      level: 0,
      duration_ms: probeStatus === "silent" ? 2_500 : 0,
      helper_present: true,
      errors: ["native probe failed"],
    });
    window.__TAURI__ = { core: { invoke: invokeMock } };
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("本地中文实时识别可用");

    fireEvent.click(screen.getByRole("button", { name: "检查麦克风" }));

    if (probeStatus === "silent") {
      expect(await screen.findByText(/当前安静，可以开始录音/)).toBeVisible();
      expect(screen.getByLabelText("输入音量 0.0%")).toHaveAttribute("data-probe-status", "silent");
    } else {
      expect(await screen.findByRole("alert")).toHaveTextContent(expectedMessage);
      expect(screen.getByLabelText("检查后显示输入音量")).toHaveAttribute("data-probe-status", probeStatus);
    }
  });

  it("allows local recording when AI is unconfigured but blocks unavailable local ASR", async () => {
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/v2/storage/preflight")) {
        return Promise.resolve(response({
          allowed: true,
          writable_capacity_bytes: 4 * 1024 ** 3,
          estimated_meeting_bytes: 110 * 1024 ** 2,
        }));
      }
      return Promise.resolve(response({
        llm: { configured: false },
        asr: { realtime_asr_available: false, realtime_providers: [] },
      }));
    });
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    fireEvent.click(screen.getByText("运行详情"));
    expect(await screen.findByText("AI 未配置，会议仍可录音和转写")).toBeVisible();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    expect(screen.getByRole("button", { name: "开始会议" })).toBeDisabled();
    expect(screen.getByText("本地实时识别不可用")).toBeVisible();
  });

  it("uses provider status instead of treating configured health as a connected runtime", async () => {
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/v2/storage/preflight")) {
        return Promise.resolve(response({
          allowed: true,
          writable_capacity_bytes: 4 * 1024 ** 3,
          estimated_meeting_bytes: 110 * 1024 ** 2,
        }));
      }
      if (url.endsWith("/providers/status")) {
        return Promise.resolve(response({
          configured: true,
          runtime_synced: false,
          probe_status: "not_run",
          model: "gpt-5.5",
        }));
      }
      return Promise.resolve(response({
        llm: { configured: true, provider: "relay", model: "gpt-5.5" },
        asr: { realtime_asr_available: true, realtime_providers: ["funasr_realtime"] },
      }));
    });

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    fireEvent.click(screen.getByText("运行详情"));
    expect(await screen.findByText("gpt-5.5 已保存，AI 待连接")).toBeVisible();
    expect(screen.queryByText("gpt-5.5 已配置")).not.toBeInTheDocument();
  });

  it("keeps a slow provider as a warning without blocking local recording", async () => {
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/v2/storage/preflight")) {
        return Promise.resolve(response({
          allowed: true,
          writable_capacity_bytes: 4 * 1024 ** 3,
          estimated_meeting_bytes: 110 * 1024 ** 2,
        }));
      }
      if (url.endsWith("/providers/status")) {
        return Promise.resolve(response({
          configured: true,
          runtime_synced: true,
          probe_status: "succeeded",
          model: "gpt-5.5",
          ...slowProviderEvidence,
        }));
      }
      return Promise.resolve(response({
        llm: {
          configured: true,
          provider: "relay",
          model: "gpt-5.5",
          ...slowProviderEvidence,
        },
        asr: { realtime_asr_available: true, realtime_providers: ["funasr_realtime"] },
      }));
    });

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    fireEvent.click(screen.getByText("运行详情"));
    const status = await screen.findByText(/AI 可连接，但实时教练延迟过高/);
    expect(status).toBeVisible();
    expect(status).toHaveTextContent("3000ms > 2500ms");
    expect(status.closest("div")).toHaveClass("preflight-status--warning");
    expect(screen.getByText("本地中文实时识别可用")).toBeVisible();
  });

  it("shows realtime readiness as pending when probe evidence is incomplete", async () => {
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/v2/storage/preflight")) {
        return Promise.resolve(response({
          allowed: true,
          writable_capacity_bytes: 4 * 1024 ** 3,
          estimated_meeting_bytes: 110 * 1024 ** 2,
        }));
      }
      if (url.endsWith("/providers/status")) {
        return Promise.resolve(response({
          configured: true,
          runtime_synced: true,
          probe_status: "succeeded",
          model: "gpt-5.5",
          operational: true,
          realtime_ready: null,
          probe_latency_ms: null,
          probe_usage: null,
          realtime_cutoff_ms: 2_500,
        }));
      }
      return Promise.resolve(response({
        llm: { configured: true, provider: "relay", model: "gpt-5.5" },
        asr: { realtime_asr_available: true, realtime_providers: ["funasr_realtime"] },
      }));
    });

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    fireEvent.click(screen.getByText("运行详情"));
    const status = await screen.findByText(/已连接，实时性待确认/);
    expect(status).toBeVisible();
    expect(status).toHaveTextContent("会议仍可录音和转写");
    expect(status.closest("div")).toHaveClass("preflight-status--warning");
    expect(screen.queryByText(/^AI 已连接 · gpt-5\.5$/)).not.toBeInTheDocument();
  });

  it("surfaces an open realtime circuit instead of calling it connected", async () => {
    const circuit = {
      state: "open",
      reason: "realtime_provider_recovery_probe_required",
      failure_count: 4,
      retry_after_ms: 0,
      half_open: false,
      identity_generation: 7,
      last_failure_class: "timeout",
    };
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/v2/storage/preflight")) {
        return Promise.resolve(response({
          allowed: true,
          writable_capacity_bytes: 4 * 1024 ** 3,
          estimated_meeting_bytes: 110 * 1024 ** 2,
        }));
      }
      if (url.endsWith("/providers/status")) {
        return Promise.resolve(response({
          configured: true,
          runtime_synced: true,
          probe_status: "not_run",
          model: "gpt-5.5",
          operational: null,
          realtime_ready: null,
          realtime_circuit: circuit,
        }));
      }
      return Promise.resolve(response({
        llm: { configured: true, provider: "relay", model: "gpt-5.5" },
        realtime_circuit: circuit,
        asr: { realtime_asr_available: true, realtime_providers: ["funasr_realtime"] },
      }));
    });

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    const status = await screen.findByText(/实时通道连续失败/);
    expect(status).toHaveTextContent("需重新测试连接");
    expect(status).toHaveTextContent("会议仍可录音和转写");
    expect(status.closest("div")).toHaveClass("preflight-status--warning");
    expect(screen.queryByText(/已连接，实时性待确认/)).not.toBeInTheDocument();
  });

  it.each([false, true])("keeps the text model usable when the Pi check failed (Pi enabled=%s)", async (enabled) => {
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) => String(input).endsWith("/providers/status")
      ? Promise.resolve(response({
        configured: true, runtime_synced: true, model: "text-only", text_probe_status: "succeeded",
        probe_status: "failed", operational: false, realtime_ready: false,
        provider_lanes: { pi_realtime: { configured: true, enabled, circuit_status: "closed",
          probe_scope: "realtime_model_tool_call", probe_status: "failed" } },
      }))
      : original(input, init));
    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    fireEvent.click(screen.getByText("运行详情"));
    const basic = await screen.findByText("通用模型文字响应正常 · text-only");
    expect(basic.closest("div")).toHaveClass("preflight-status--ready");
    expect(screen.queryByText(/Pi 工具测试失败/)).toBeNull();
  });

  it("explicitly syncs saved desktop AI config and refreshes preflight health without probing", async () => {
    let synced = false;
    let resolveSync!: (value: unknown) => void;
    const syncResult = new Promise((resolve) => {
      resolveSync = resolve;
    });
    const fetchMock = vi.mocked(fetch);
    fetchMock.mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/providers/asr/correction-capability?")) return Promise.resolve(response(correctionCapabilityFixture(requestedCorrectionMode(url))));
      if (url.endsWith("/v2/storage/preflight")) {
        return Promise.resolve(response({
          allowed: true,
          writable_capacity_bytes: 4 * 1024 ** 3,
          estimated_meeting_bytes: 110 * 1024 ** 2,
        }));
      }
      if (url.endsWith("/providers/health")) {
        return Promise.resolve(response({
          llm: synced
            ? { configured: true, provider: "relay", model: "gpt-5.5" }
            : { configured: false },
          asr: { realtime_asr_available: true, realtime_providers: ["funasr_realtime"] },
        }));
      }
      if (url.endsWith("/providers/status")) {
        return Promise.resolve(response({
          configured: synced,
          runtime_synced: synced,
          probe_status: "not_run",
          model: synced ? "gpt-5.5" : null,
        }));
      }
      return Promise.resolve(response({}, 404));
    });
    const invokeMock = vi.fn((command: string, args?: Record<string, unknown>) => {
      void args;
      if (command === "provider_config_sync") return syncResult;
      return Promise.reject(new Error(`unexpected command: ${command}`));
    });
    window.__TAURI__ = {
      core: {
        invoke: <T,>(command: string, args?: Record<string, unknown>) => (
          invokeMock(command, args) as Promise<T>
        ),
      },
    };

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);

    fireEvent.click(screen.getByText("运行详情"));
    expect(await screen.findByText("AI 未配置，会议仍可录音和转写")).toBeVisible();
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));
    expect(screen.getByRole("button", { name: "开始会议" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "定位缺项：检查麦克风" })).toBeVisible();
    expect(invokeMock).toHaveBeenCalledTimes(4);
    expect(invokeMock).toHaveBeenCalledWith("provider_config_status", undefined);
    expect(invokeMock).toHaveBeenCalledWith("dual_track_adapter_status", undefined);
    expect(invokeMock).not.toHaveBeenCalledWith("provider_config_sync", undefined);

    fireEvent.click(screen.getByRole("button", { name: "连接 AI" }));
    expect(invokeMock).toHaveBeenCalledWith("provider_config_sync", undefined);
    expect(screen.getByRole("button", { name: "正在连接 AI" })).toBeDisabled();

    synced = true;
    resolveSync({
      command_status: "ok",
      configured: true,
      runtime_synced: true,
      errors: [],
    });

    expect(await screen.findByText(/gpt-5.5 已连接，实时性待确认/)).toBeVisible();
    expect(screen.getByText("AI 运行时已同步")).toBeVisible();
    expect(fetchMock.mock.calls.filter(([input]) => String(input).endsWith("/v2/storage/preflight"))).toHaveLength(2);
    expect(fetchMock.mock.calls.filter(([input]) => String(input).endsWith("/providers/health"))).toHaveLength(2);
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/providers/llm/probe"))).toBe(false);
  });

  it("shows desktop AI sync errors without blocking recording and transcription", async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock.mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/providers/asr/correction-capability?")) return Promise.resolve(response(correctionCapabilityFixture(requestedCorrectionMode(url))));
      if (url.endsWith("/v2/storage/preflight")) {
        return Promise.resolve(response({
          allowed: true,
          writable_capacity_bytes: 4 * 1024 ** 3,
          estimated_meeting_bytes: 110 * 1024 ** 2,
        }));
      }
      return Promise.resolve(response({
        llm: { configured: false },
        asr: { realtime_asr_available: true, realtime_providers: ["funasr_realtime"] },
      }));
    });
    const invokeMock = vi.fn().mockResolvedValue({
      command_status: "error",
      configured: true,
      runtime_synced: false,
      errors: ["系统凭据未授权"],
    });
    window.__TAURI__ = {
      core: {
        invoke: <T,>(command: string, args?: Record<string, unknown>) => (
          invokeMock(command, args) as Promise<T>
        ),
      },
    };

    render(<MeetingPreflightDialog open busy={false} onCancel={vi.fn()} onStart={vi.fn()} />);
    await screen.findByText("AI 已保存，AI 待连接");
    fireEvent.click(screen.getByLabelText("我已告知参会者并确认可以录音"));

    fireEvent.click(screen.getByRole("button", { name: "连接 AI" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("系统凭据未授权");
    expect(screen.getByRole("button", { name: "重试连接 AI" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "开始会议" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "定位缺项：检查麦克风" })).toBeVisible();
    expect(invokeMock).toHaveBeenCalledWith("provider_config_sync", undefined);
    expect(fetchMock.mock.calls.filter(([input]) => String(input).endsWith("/providers/health"))).toHaveLength(1);
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/providers/llm/probe"))).toBe(false);
  });
});
