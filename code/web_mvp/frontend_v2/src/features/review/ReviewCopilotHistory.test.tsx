import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { parseCopilotSnapshot } from "../../domain/copilotV2";
import { createInitialMeetingState } from "../../domain/reducer";
import { ReviewWorkspace } from "./ReviewWorkspace";

it("keeps all delivered cards above manual questions after ending, with notes and links but no follow-up", async () => {
  const user = userEvent.setup();
  const state = createInitialMeetingState("review-copilot");
  state.runtime = { ...state.runtime, phase: "ended" };
  const quote = "限流和熔断怎么配合？";
  state.fullTranscript = [{
    meetingId: state.meetingId, segmentId: "seg", finalId: "final", transcriptSeq: 1, text: quote,
    normalizedText: quote, startedAtMs: 1000, endedAtMs: 4000, evidenceHash: "h", revision: 1,
    createdAtMs: 1, updatedAtMs: 1,
  }];
  state.fullTranscriptState = "ready";
  const body = "**原理**\n- 主动限制并发\n- 隔离故障";
  state.copilotV2 = parseCopilotSnapshot({
    enabled: false, automatic: false,
    cards: Array.from({ length: 5 }, (_, index) => ({
      id: String(index), job_id: "job-" + index, kind: "deep_answer", headline: "解答 " + index, body,
      time_range_ms: { start_ms: 1000, end_ms: 4000 }, grounding_mode: "grounded",
      evidence: [{ source_type: "transcript", segment_id: "seg", transcript_seq: 1, quote, start_ms: 1000, end_ms: 4000 }],
    })),
  });
  const createNote = vi.fn().mockImplementation(async (meetingId, draft) => ({ ...draft, meetingId, status: "active" }));
  const api = { createNote, getAskThreads: vi.fn().mockResolvedValue([]), listNotes: vi.fn().mockResolvedValue([]) };
  render(<ReviewWorkspace state={state} api={api} onReloadTranscript={vi.fn()} onReloadAudio={vi.fn()} onExport={vi.fn()} />);
  await user.click(screen.getByRole("tab", { name: "会中建议与问答" }));
  const history = screen.getByRole("region", { name: "实时副驾" });
  const questions = screen.getByRole("region", { name: "手动问答" });
  expect(history.compareDocumentPosition(questions)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  const cards = within(history).getAllByRole("article");
  expect(cards).toHaveLength(5);
  expect(within(history).queryByText("继续追问")).toBeNull();
  const card = within(cards[0]);
  expect(card.getByText("00:01–00:04")).toBeVisible();
  expect(card.getByText("深度解答")).toBeVisible();
  expect(card.getByText("原理").tagName).toBe("STRONG");
  expect(card.getAllByRole("listitem")).toHaveLength(2);
  await user.click(card.getByRole("button", { name: "存为笔记" }));
  expect(createNote).toHaveBeenCalledWith(state.meetingId, expect.objectContaining({
    body, title: "实时副驾 · 解答 0", evidence: [expect.objectContaining({ segmentId: "seg" })],
  }));
  expect(await card.findByRole("button", { name: "已存笔记" })).toBeDisabled();
  await user.click(card.getByRole("button", { name: /会议原话/ }));
  expect(screen.getByRole("tab", { name: "会议文字" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText(quote)).toBeVisible();
});
