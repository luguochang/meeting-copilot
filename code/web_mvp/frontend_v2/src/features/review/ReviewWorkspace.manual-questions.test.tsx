import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { MeetingApi } from "../../api/client";
import type { AskAiMessage, AskAiThread, TranscriptSegment } from "../../domain/events";
import { segmentDomId } from "../live-meeting/domIds";
import { createInitialMeetingState } from "../../domain/reducer";
import { ReviewWorkspace } from "./ReviewWorkspace";

const base = {
  meetingId: "ended-manual", threadId: "ask-1", scope: "meeting", status: "completed",
  pinnedKind: null, errorClass: null, createdAtMs: 1, updatedAtMs: 1,
} as const;
const messages: AskAiMessage[] = [
  { ...base, messageId: "q", role: "user", content: "谁负责复核？", evidence: [] },
  { ...base, messageId: "a", role: "assistant", content: "周宁负责复核。",
    evidence: [{ segmentId: "s1", quote: "周宁负责", transcriptSeq: 1, startMs: 65_000, endMs: 66_000 }] },
];
const thread: AskAiThread = { ...base, title: "分工", messages };

const segment: TranscriptSegment = { meetingId: base.meetingId, segmentId: "s1", finalId: "f1", transcriptSeq: 1,
  text: "周宁负责", normalizedText: "周宁负责", startedAtMs: 65_000, endedAtMs: 66_000,
  revision: 1, evidenceHash: "hash", createdAtMs: 1, updatedAtMs: 1 };

function openReview(api: Pick<MeetingApi, "getAskThreads" | "createNote">) {
  const page = (meetingId: string, fullTranscript: TranscriptSegment[] = []) => {
    const initial = createInitialMeetingState(meetingId);
    return <ReviewWorkspace api={api} state={{ ...initial, runtime: { ...initial.runtime, phase: "ended" },
      fullTranscript, fullTranscriptState: fullTranscript.length ? "ready" : "loading" }}
      onReloadTranscript={vi.fn()} onReloadAudio={vi.fn()} onExport={vi.fn()} />;
  };
  const view = render(page(base.meetingId));
  expect(api.getAskThreads).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("tab", { name: "会中建议与问答" }));
  return (meetingId: string, fullTranscript?: TranscriptSegment[]) => view.rerender(page(meetingId, fullTranscript));
}

it("shows saved manual exchanges and their evidence in an ended meeting without any Pi activity", async () => {
  const api = { getAskThreads: vi.fn().mockResolvedValue([thread]), createNote: vi.fn().mockResolvedValue({ status: "active" }) };
  const reload = openReview(api);
  expect(await screen.findByText("谁负责复核？")).toBeVisible();
  expect(screen.getByText("周宁负责复核。")).toBeVisible();
  expect(api.getAskThreads).toHaveBeenCalledWith(base.meetingId, expect.any(AbortSignal));
  expect(screen.queryByText("本场会议还没有问答与建议记录。")).toBeNull();
  expect(api.createNote).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "存为笔记" }));
  expect(await screen.findByRole("button", { name: "已存笔记" })).toBeDisabled();
  expect(api.createNote).toHaveBeenCalledWith(base.meetingId, expect.objectContaining({
    body: messages[1].content, sourceMessageId: "a", sourceKind: "ask_ai", evidence: messages[1].evidence,
  }));
  fireEvent.click(screen.getByText(/查看全部依据/));
  fireEvent.click(screen.getByRole("button", { name: /会议原话 1.*01:05/ }));
  expect(screen.getByRole("tab", { name: "会议文字" })).toHaveAttribute("aria-selected", "true");
  // Let navigation settle while the complete transcript is still in flight.
  await act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())));
  reload(base.meetingId, [segment]);
  await waitFor(() => expect(document.getElementById(segmentDomId("s1"))).toHaveFocus());
});

it("ignores the first meeting's late read after a second meeting opens", async () => {
  let finishFirst!: (threads: AskAiThread[]) => void;
  const api = { getAskThreads: vi.fn().mockImplementationOnce(() => new Promise<AskAiThread[]>((resolve) => { finishFirst = resolve; }))
    .mockResolvedValueOnce([]) };
  const reload = openReview(api);
  reload("second-meeting");
  await screen.findByText("本场会议没有手动问答记录。");
  expect(api.getAskThreads).toHaveBeenLastCalledWith("second-meeting", expect.any(AbortSignal));
  expect(api.getAskThreads.mock.calls[0][1].aborted).toBe(true);
  finishFirst([thread]);
  await Promise.resolve();
  expect(screen.queryByText("谁负责复核？")).toBeNull();
});

it("retries a failed manual history read without reporting an empty meeting", async () => {
  const api = { getAskThreads: vi.fn().mockRejectedValueOnce(new Error("连接暂时中断")).mockResolvedValueOnce([]) };
  openReview(api);
  expect(await screen.findByText(/连接暂时中断/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "重试读取手动问答" }));
  await waitFor(() => expect(screen.getByText("本场会议没有手动问答记录。")).toBeVisible());
});

it("blocks Markdown images and scripts in saved replies", async () => {
  const content = "**已答复** ![x](https://example.com/a.png) <script>unsafe()</script>";
  openReview({ getAskThreads: vi.fn().mockResolvedValue([{ ...thread, messages: [{ ...messages[1], content }] }]) });
  expect((await screen.findByText("已答复")).closest("article")?.querySelector("img, script")).toBeNull();
});
