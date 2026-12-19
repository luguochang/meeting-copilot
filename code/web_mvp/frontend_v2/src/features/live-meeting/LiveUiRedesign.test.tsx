import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { MeetingApi } from "../../api/client";
import type { MeetingViewState } from "../../domain/events";
import { createInitialMeetingState } from "../../domain/reducer";
import { MeetingHistory } from "../history/MeetingHistory";
import { ReviewWorkspace } from "../review/ReviewWorkspace";
import { MeetingSplitPane } from "./MeetingSplitPane";

describe("Frontend UX Redesign guarantees", () => {
  it("gives the transcript pane 68% default width and supports collapsing the AI sidebar", () => {
    window.localStorage.clear();
    const { container, rerender } = render(
      <MeetingSplitPane>
        <section className="meeting-view-panel--transcript">文字区</section>
        <section className="meeting-view-panel--coach">AI 区</section>
      </MeetingSplitPane>,
    );

    const separator = screen.getByRole("separator", { name: "调整文字稿与助手宽度" });
    expect(separator).toHaveAttribute("aria-valuenow", "68");
    expect(separator).toHaveAttribute("aria-valuemin", "50");
    expect(separator).toHaveAttribute("aria-valuemax", "82");
    expect(container.querySelector(".meeting-split-pane")).not.toHaveClass("is-ai-collapsed");

    rerender(
      <MeetingSplitPane aiCollapsed>
        <section className="meeting-view-panel--transcript">文字区</section>
        <section className="meeting-view-panel--coach">AI 区</section>
      </MeetingSplitPane>,
    );
    expect(container.querySelector(".meeting-split-pane")).toHaveClass("is-ai-collapsed");
  });

  it("shows honest audio-only state instead of 20% waiting progress when no speech was captured", async () => {
    const user = userEvent.setup();
    const base = createInitialMeetingState("audio-only-meeting");
    const state: MeetingViewState = {
      ...base,
      runtime: { ...base.runtime, phase: "ended" },
      audio: { ...base.audio, status: "saved", durationMs: 156_696 },
      fullTranscriptState: "ready",
      fullTranscript: [],
      reviewJobs: {},
    };

    render(
      <ReviewWorkspace
        state={state}
        onReloadTranscript={vi.fn()}
        onReloadAudio={vi.fn()}
        onExport={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByText("仅有录音")).toBeVisible();
    expect(screen.getByText("已保存录音，未识别到有效发言")).toBeVisible();
    expect(screen.queryByText("20%")).not.toBeInTheDocument();
    expect(screen.queryByText(/等待开始/)).not.toBeInTheDocument();

    const exportButton = screen.getByRole("button", { name: "导出会议" });
    expect(exportButton).toHaveTextContent("导出");

    await user.click(screen.getByRole("button", { name: "回放录音" }));
    expect(screen.getByRole("tab", { name: /录音/ })).toHaveAttribute("aria-selected", "true");
  });

  it("labels zero-segment saved recordings honestly in meeting history", async () => {
    window.sessionStorage.clear();
    const api = {
      listMeetingsPage: vi.fn().mockResolvedValue({
        meetings: [{
          meetingId: "rec_audio_only",
          title: "静音外放测试",
          phase: "ended",
          startedAtMs: 1_000,
          endedAtMs: 61_000,
          createdAtMs: 1_000,
          updatedAtMs: 61_000,
          segmentCount: 0,
          suggestionCount: 0,
          audioDurationMs: 60_000,
          audioStatus: "saved",
          hasMinutes: false,
        }],
        hasMore: false,
        nextCursor: null,
      }),
      listMeetings: vi.fn().mockResolvedValue({ meetings: [] }),
      deleteMeeting: vi.fn(),
      retryImportJob: vi.fn(),
    } as unknown as MeetingApi;

    render(<MeetingHistory api={api} onOpenMeeting={vi.fn()} />);

    const row = await screen.findByRole("button", { name: "打开会议：静音外放测试" });
    expect(row).toHaveTextContent("仅有录音 · 暂无文字");
  });
});
