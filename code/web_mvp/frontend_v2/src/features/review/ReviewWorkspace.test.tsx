import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { MeetingAudioWithTracks } from "../../api/schema";
import { createInitialMeetingState } from "../../domain/reducer";
import type { MeetingViewState, ReviewJobStatus, TranscriptSegment } from "../../domain/events";
import { ReviewWorkspace } from "./ReviewWorkspace";
import { segmentDomId } from "../live-meeting/domIds";
import baseStyles from "../../styles.css?inline";
import reviewStyles from "../../styles/review-workspace.css?raw";

function segment(sequence: number): TranscriptSegment {
  return {
    meetingId: "meeting-review",
    segmentId: `segment-${sequence}`,
    finalId: `final-${sequence}`,
    transcriptSeq: sequence,
    text: `原始会议内容 ${sequence}`,
    normalizedText: `已确认会议内容 ${sequence}`,
    startedAtMs: sequence * 1_000,
    endedAtMs: sequence * 1_000 + 800,
    revision: 2,
    evidenceHash: `hash-${sequence}`,
    createdAtMs: sequence * 1_000,
    updatedAtMs: sequence * 1_000 + 900,
  };
}

function endedState(): MeetingViewState {
  const state = createInitialMeetingState("meeting-review");
  return {
    ...state,
    runtime: { ...state.runtime, phase: "ended" },
  };
}

async function openActions(state: MeetingViewState) {
  const user = userEvent.setup();
  render(
    <ReviewWorkspace
      state={state}
      onReloadTranscript={vi.fn()}
      onReloadAudio={vi.fn()}
      onExport={vi.fn().mockResolvedValue(undefined)}
    />,
  );
  await user.click(screen.getByRole("tab", { name: "决策与待办" }));
}

describe("ReviewWorkspace", () => {
  it("keeps the export menu aligned to the end of a wrapped row and the announcement one pixel wide", () => {
    const styles = document.createElement("style");
    styles.textContent = baseStyles + "\n" + reviewStyles;
    document.head.append(styles);
    try {
      const { container } = render(
        <ReviewWorkspace
          state={endedState()}
          onReloadTranscript={vi.fn()}
          onReloadAudio={vi.fn()}
          onExport={vi.fn().mockResolvedValue(undefined)}
        />,
      );
      const trigger = screen.getByRole("button", { name: "导出会议" });
      fireEvent.click(trigger);
      const menu = screen.getByRole("menu", { name: "导出格式" });
      const anchor = trigger.parentElement!;
      expect(anchor).toContainElement(menu);
      expect(within(menu).getAllByRole("menuitem")).toHaveLength(3);
      expect(getComputedStyle(anchor.parentElement!).flexWrap).toBe("wrap");
      expect.soft(getComputedStyle(anchor).marginInlineStart).toBe("auto");

      const announcement = container.querySelector<HTMLElement>('.sr-live[aria-live="polite"]')!;
      expect(announcement).toHaveTextContent("没有可复盘的会议文字");
      expect.soft(getComputedStyle(announcement).width).toBe("1px");
    } finally {
      styles.remove();
    }
  });

  it("closes the export menu with Escape or an outside click and restores trigger focus", async () => {
    const user = userEvent.setup();
    render(
      <ReviewWorkspace
        state={endedState()}
        onReloadTranscript={vi.fn()}
        onReloadAudio={vi.fn()}
        onExport={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    const trigger = screen.getByRole("button", { name: "导出会议" });
    await user.click(trigger);
    expect(screen.getByRole("menu", { name: "导出格式" })).toBeVisible();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu", { name: "导出格式" })).toBeNull();
    expect(trigger).toHaveFocus();

    await user.click(trigger);
    await user.click(document.body);
    expect(screen.queryByRole("menu", { name: "导出格式" })).toBeNull();
  });

  it("falls back to an authenticated blob when direct audio metadata cannot load", async () => {
    const state = endedState();
    state.audioDetail = {
      meetingId: state.meetingId,
      status: "saved",
      assembled: true,
      playbackUrl: "/v2/meetings/meeting-review/audio/content",
      format: "wav",
      fileSizeBytes: 64_044,
      chunkCount: 1,
      durationMs: 2_000,
      tracks: ["microphone"],
      chunks: [],
    };
    state.audioLoadState = "ready";
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      blob: async () => new Blob([new Uint8Array(64)], { type: "audio/wav" }),
    });
    const createObjectURL = vi.fn().mockReturnValue("blob:meeting-audio");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    vi.stubGlobal("URL", { ...URL, createObjectURL, revokeObjectURL });

    const user = userEvent.setup();
    const view = render(
      <ReviewWorkspace
        state={state}
        onReloadTranscript={vi.fn()}
        onReloadAudio={vi.fn()}
        onExport={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    await user.click(screen.getByRole("tab", { name: "录音" }));
    const audio = view.container.querySelector("audio");
    expect(audio).not.toBeNull();

    fireEvent.error(audio as HTMLAudioElement);

    await waitFor(() => expect(fetchSpy).toHaveBeenCalledWith(
      "/v2/meetings/meeting-review/audio/content",
      expect.objectContaining({
        credentials: "same-origin",
        headers: { Accept: "audio/wav" },
      }),
    ));
    await waitFor(() => expect(audio).toHaveAttribute("src", "blob:meeting-audio"));
    view.unmount();
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:meeting-audio");
    vi.unstubAllGlobals();
  });

  it("defaults multi-epoch recordings to the complete continued meeting", async () => {
    const state = endedState();
    state.audioDetail = {
      meetingId: state.meetingId,
      status: "saved",
      overallStatus: "saved",
      assembled: true,
      playbackUrl: "/v2/meetings/meeting-review/audio/content",
      format: "wav",
      fileSizeBytes: 696_558,
      chunkCount: 6,
      durationMs: 21_765,
      tracks: ["microphone"],
      chunks: [],
      expectedTracks: ["microphone"],
      trackStates: [
        {
          trackId: "microphone",
          source: "microphone",
          epoch: 1,
          status: "ready",
          durationMs: 10_800,
          chunkCount: 3,
          fileSizeBytes: 345_644,
          playbackUrl: "/v2/meetings/meeting-review/audio/tracks/microphone/content?epoch=1",
          errorClass: null,
          firstSequence: 0,
          lastSequence: 2,
          firstTimestampMs: 1_000,
          lastTimestampMs: 11_000,
        },
        {
          trackId: "microphone",
          source: "microphone",
          epoch: 2,
          status: "ready",
          durationMs: 10_965,
          chunkCount: 3,
          fileSizeBytes: 350_914,
          playbackUrl: "/v2/meetings/meeting-review/audio/tracks/microphone/content?epoch=2",
          errorClass: null,
          firstSequence: 0,
          lastSequence: 2,
          firstTimestampMs: 11_001,
          lastTimestampMs: 21_001,
        },
      ],
      derivedAssets: [],
      mixedCreateUrl: "/v2/meetings/meeting-review/audio/mixed",
    } as MeetingAudioWithTracks;
    state.audioLoadState = "ready";

    const user = userEvent.setup();
    const view = render(
      <ReviewWorkspace
        state={state}
        onReloadTranscript={vi.fn()}
        onReloadAudio={vi.fn()}
        onExport={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    await user.click(screen.getByRole("tab", { name: "录音" }));

    expect(screen.getByText("已按时间顺序串联 2 段续录 · 0:22")).toBeVisible();
    expect(screen.getByText("2 段续录")).toBeVisible();
    expect(screen.queryByText("本次录音不完整")).not.toBeInTheDocument();
    expect(screen.getByText("1 / 1")).toBeVisible();
    expect(view.container.querySelector("audio")).toHaveAttribute(
      "src",
      "/v2/meetings/meeting-review/audio/content",
    );
  });

  it("renders semantic paragraphs while retaining every checkpoint evidence anchor", async () => {
    const user = userEvent.setup();
    const state = {
      ...createInitialMeetingState("meeting-review"),
      fullTranscript: [segment(1), segment(2), segment(3)],
      fullTranscriptState: "ready" as const,
      decisionCandidates: [{
        id: "decision-semantic-anchor",
        text: "确认第二条片段的上下文",
        status: "confirmed" as const,
        confidence: 0.95,
        evidenceSegmentIds: ["segment-2"],
        evidenceSpans: [],
        updatedAtMs: 3_000,
      }],
      semanticParagraphs: [
        {
          meetingId: "meeting-review",
          paragraphId: "paragraph-1",
          revision: 2,
          text: "已确认会议内容 1，已确认会议内容 2。",
          startMs: 1_000,
          endMs: 2_800,
          status: "stable" as const,
          checkpointIds: ["segment-1", "segment-2"],
          createdAtMs: 1_000,
          updatedAtMs: 2_900,
        },
        {
          meetingId: "meeting-review",
          paragraphId: "paragraph-2",
          revision: 1,
          text: "已确认会议内容 3。",
          startMs: 3_000,
          endMs: 3_800,
          status: "stable" as const,
          checkpointIds: ["segment-3"],
          createdAtMs: 3_000,
          updatedAtMs: 3_900,
        },
      ],
    };

    render(
      <ReviewWorkspace
        state={state}
        onReloadTranscript={vi.fn()}
        onReloadAudio={vi.fn()}
        onExport={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    await user.click(screen.getByRole("tab", { name: "决策与待办" }));
    await user.click(screen.getByRole("button", { name: "查看依据" }));

    const panel = screen.getByRole("tabpanel");
    expect(panel).toHaveClass("review-tab-panel--transcript");
    expect(screen.getByText("2 个语义段落 · 3 条识别片段")).toBeVisible();
    expect(screen.getByText("2 段已保存")).toBeVisible();
    expect(screen.queryByText("2 段已确认")).not.toBeInTheDocument();
    expect(panel.querySelectorAll(".transcript-segment")).toHaveLength(2);
    expect(screen.getByText("已确认会议内容 1，已确认会议内容 2。")).toBeVisible();
    expect(screen.getByText("已确认会议内容 3。")).toBeVisible();
    expect(document.getElementById(segmentDomId("segment-1"))).not.toBeNull();
    expect(document.getElementById(segmentDomId("segment-2"))).not.toBeNull();
    expect(document.getElementById(segmentDomId("segment-3"))).not.toBeNull();
    await waitFor(() => expect(
      document.getElementById(segmentDomId("segment-2"))?.closest(".transcript-segment"),
    ).toHaveClass("is-evidence-target"));
  });

  it("keeps saved live suggestions beside structured minutes and de-duplicates open questions", async () => {
    const state = endedState();
    state.minutes = {
      meetingId: state.meetingId,
      jobId: "minutes-1",
      version: 1,
      status: "ready",
      markdown: "# 会议纪要",
      structured: {
        decisions: ["先灰度 5%"],
        action_items: [],
        risks: [],
        open_questions: ["谁负责回滚？"],
      },
      createdAtMs: 1,
      updatedAtMs: 1,
    };
    state.suggestions = [{
      suggestionId: "suggestion-1",
      meetingId: state.meetingId,
      jobId: "suggestion-job-1",
      generationId: "generation-1",
      evidenceSegmentId: "segment-1",
      evidenceTranscriptSeq: 1,
      evidenceHash: "hash-1",
      stateRevision: 1,
      status: "committed",
      draftText: "确认回滚负责人",
      draftSeq: 1,
      text: "上线前确认回滚负责人",
      finalDraftSeq: 1,
      feedback: "kept",
      createdAtMs: 1,
      updatedAtMs: 1,
      committedAtMs: 1,
    }];
    state.openQuestions = [{
      id: "question-1",
      text: "谁负责回滚?",
      status: "open",
      evidenceSegmentIds: ["segment-1"],
      updatedAtMs: 1,
    }];

    await openActions(state);

    expect(screen.getByText("先灰度 5%")).toBeVisible();
    expect(screen.getByText("上线前确认回滚负责人")).toBeVisible();
    expect(screen.getAllByText(/谁负责回滚/)).toHaveLength(1);
    expect(screen.getByRole("button", { name: "查看上下文" })).toBeVisible();
  });

  it("treats explicit structured empty arrays as authoritative", async () => {
    const state = endedState();
    state.minutes = {
      meetingId: state.meetingId,
      jobId: "minutes-empty",
      version: 1,
      status: "ready",
      markdown: "## 已确认决策\n- 已过期的旧决策",
      structured: { decisions: [], action_items: [], risks: [], open_questions: [] },
      createdAtMs: 1,
      updatedAtMs: 1,
    };

    await openActions(state);

    expect(screen.queryByText("已过期的旧决策")).not.toBeInTheDocument();
    expect(screen.getByText("本次会议尚未形成明确决策或行动项。")).toBeVisible();
    expect(screen.getByText("没有未闭环风险或待确认问题。")).toBeVisible();
  });

  it("recovers real legacy headings without treating code or nested lists as decisions", async () => {
    const state = endedState();
    state.minutes = {
      meetingId: state.meetingId,
      jobId: "minutes-legacy",
      version: 1,
      status: "ready",
      markdown: [
        "## 已确认重点",
        "- 先灰度 5%",
        "  - 嵌套说明不是决策",
        "```md",
        "## 已确认重点",
        "- 代码示例不是决策",
        "```",
        "## 行动项",
        "- 确认回滚负责人 (owner: 李四, deadline: 上线前)",
      ].join("\n"),
      structured: null,
      createdAtMs: 1,
      updatedAtMs: 1,
    };

    await openActions(state);

    expect(screen.getByText("先灰度 5%")).toBeVisible();
    expect(screen.getByText("确认回滚负责人")).toBeVisible();
    expect(screen.queryByText("嵌套说明不是决策")).not.toBeInTheDocument();
    expect(screen.queryByText("代码示例不是决策")).not.toBeInTheDocument();
  });

  it.each([
    ["running", false, "会议纪要正在生成，完成后显示决策与行动项。"],
    ["failed", false, "决策与行动项暂未生成，请从页面顶部重试会议纪要。"],
    ["failed", true, "识别语义质量不足，决策与行动项提取已暂停。"],
  ] as Array<[ReviewJobStatus, boolean, string]>) (
    "shows the actual %s minutes state in the actions tab",
    async (status, qualityPaused, expected) => {
      const state = endedState();
      state.reviewJobs.minutes = {
        id: "minutes-job",
        meetingId: state.meetingId,
        kind: "minutes",
        status,
        attempts: 1,
        maxAttempts: 3,
        errorClass: status === "failed" ? "ProviderError" : null,
        output: null,
        updatedAtMs: 1,
        completedAtMs: status === "failed" ? 1 : null,
      };
      state.diagnostics = qualityPaused
        ? {
            formal_derivation_status: "suppressed_by_asr_semantic_quality",
            degradation_reasons: ["asr_semantic_quality_blocked"],
          }
        : {};

      await openActions(state);

      expect(screen.getByText(expected)).toBeVisible();
      expect(screen.queryByText("本次会议尚未形成明确决策或行动项。")).not.toBeInTheDocument();
    },
  );

  it("distinguishes an unconfigured AI provider from an active retry", async () => {
    const state = endedState();
    state.fullTranscript = [{ ...segment(1), normalizedText: "" }];
    state.fullTranscriptState = "ready";
    state.reviewJobs = {
      minutes: {
        id: "minutes-deferred",
        meetingId: state.meetingId,
        kind: "minutes",
        status: "retry_wait",
        attempts: 0,
        maxAttempts: 3,
        errorClass: "ProviderRuntimeNotConfiguredDeferred",
        output: null,
        updatedAtMs: 1,
        completedAtMs: null,
      },
      approach: {
        id: "approach-deferred",
        meetingId: state.meetingId,
        kind: "approach",
        status: "retry_wait",
        attempts: 0,
        maxAttempts: 3,
        errorClass: "ProviderRuntimeNotConfiguredDeferred",
        output: null,
        updatedAtMs: 1,
        completedAtMs: null,
      },
    };

    await openActions(state);
    const user = userEvent.setup();
    await user.click(screen.getByRole("tab", { name: "复盘" }));

    expect(screen.getByText("会议纪要：等待配置 AI")).toBeVisible();
    expect(screen.getByText("AI 尚未配置。配置 AI 后会继续生成会后产物。")).toBeVisible();
    expect(screen.getByText("会议纪要尚未生成。")).toBeVisible();
    expect(screen.getByText("分析建议尚未生成。")).toBeVisible();
    expect(screen.queryByText("会议纪要：正在重试")).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "会议文字" }));
    const transcriptHeading = screen.getByRole("heading", { name: "完整会议文字" });
    expect(within(transcriptHeading.parentElement!).getByText("1 段已保存")).toBeVisible();
    expect(screen.queryByText("1 段已确认")).not.toBeInTheDocument();
    expect(screen.getByText("原始会议内容 1")).toBeVisible();
    expect(document.getElementById(segmentDomId("segment-1"))).not.toBeNull();
  });

  it("does not claim review jobs are generating when no final transcript exists", () => {
    const state = endedState();
    state.audioDetail = {
      meetingId: state.meetingId,
      status: "saved",
      assembled: true,
      playbackUrl: "/v2/meetings/meeting-review/audio/content",
      format: "wav",
      fileSizeBytes: 128,
      chunkCount: 1,
      durationMs: 60_000,
      tracks: ["microphone"],
      chunks: [],
    };

    render(
      <ReviewWorkspace
        state={state}
        onReloadTranscript={vi.fn()}
        onReloadAudio={vi.fn()}
        onExport={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByText("本次没有形成可确认的会议文字，录音已保存；补充有效音频后可重新整理。")).toBeVisible();
    expect(screen.getByText("本次没有形成可确认的会议文字，暂时没有可生成的分析建议。")).toBeVisible();
    expect(screen.queryByText("会议纪要正在生成，完成后会自动出现在这里。")).not.toBeInTheDocument();
  });
});

describe("delivery P0 review", () => {
  it("shows only saved audio when zero words coexist with obsolete jobs", () => {
    const state = endedState();
    state.audio = { ...state.audio, status: "saved", durationMs: 1200 };
    state.reviewJobs.index = { id: "old", meetingId: state.meetingId, kind: "index", status: "succeeded",
      attempts: 1, maxAttempts: 3, errorClass: null, output: null, updatedAtMs: 1, completedAtMs: 1 };
    render(<ReviewWorkspace state={state} onReloadTranscript={vi.fn()} onReloadAudio={vi.fn()} onExport={vi.fn()} />);
    expect(screen.getByText("已保存录音，未识别到有效发言")).toBeVisible();
    expect(screen.queryByText(/等待开始|^20%$|^处理中$/)).toBeNull();
    expect(screen.getByRole("button", { name: "回放录音" })).toBeEnabled();
  });

  it("blocks source-ineligible retry and offers transcript verification", () => {
    const state = endedState();
    state.fullTranscript = [segment(1)];
    state.reviewJobs.minutes = { id: "old", meetingId: state.meetingId, kind: "minutes", status: "failed",
      attempts: 1, maxAttempts: 3, errorClass: "post_meeting_source_ineligible", retryable: false,
      output: null, updatedAtMs: 1, completedAtMs: 1 };
    render(<ReviewWorkspace state={state} onRetryReviewJob={vi.fn()} onReloadTranscript={vi.fn()}
      onReloadAudio={vi.fn()} onExport={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /重试会议纪要|手动重新生成会议纪要/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "核对会议文字" }));
    expect(screen.getByRole("tab", { name: /会议文字/ })).toHaveAttribute("aria-selected", "true");
  });
});

it("delivery P0 retains a server recording gap when opening review in a new tab", () => {
  const state = endedState();
  state.audio = { ...state.audio, status: "partial_failure", durationMs: 6600 };
  state.diagnostics = { recording_integrity: { confirmed_duration_ms: 6600, gaps: [{ start_ms: 6600, end_ms: 12520 }] } };
  render(<ReviewWorkspace state={state} onReloadTranscript={vi.fn()} onReloadAudio={vi.fn()} onExport={vi.fn()} />);
  expect(screen.getByText(/已确认保存时长：00:06.600.*00:06.600–00:12.520/)).toBeVisible();
  expect(screen.queryByText(/录音已保存|^20%$/)).toBeNull();
});

it.each(["周五发布", "  "])("delivery P0 uses saved human text instead of a stale ASR blocker (%s)", (text) => {
  const state = endedState();
  state.fullTranscript = [segment(1)];
  state.audio = { ...state.audio, status: "saved", durationMs: 1100 };
  state.diagnostics = { formal_derivation_status: "suppressed_by_asr_semantic_quality" };
  state.documents = { transcript: {
    documentId: "draft", meetingId: state.meetingId, kind: "transcript", revision: 4, sourceRevision: 3,
    contentJson: { segments: [{ text }] }, aiVersion: 1, userVersion: 1, source: "user_final",
    dirtyState: "saved", updatedAtMs: 2,
  } };
  render(<ReviewWorkspace state={state} onRetryReviewJob={vi.fn()} onReloadTranscript={vi.fn()}
    onReloadAudio={vi.fn()} onExport={vi.fn()} />);
  if (text.trim()) expect(screen.getByRole("button", { name: "重新生成会议纪要" })).toBeEnabled();
  else expect(screen.getByText("已保存录音，未识别到有效发言")).toBeVisible();
});
