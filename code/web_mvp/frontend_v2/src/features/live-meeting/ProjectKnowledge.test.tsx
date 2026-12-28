import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { HttpMeetingApi, type MeetingApi } from "../../api/client";
import type { KnowledgeApi } from "../../api/knowledge";
import { parseDocumentSourceEvidence, serializeDocumentSource } from "../../api/sourceEvidence";
import { ReviewAskHistory } from "../review/ReviewAskHistory";
import { AiWorkspace } from "./AiWorkspace";
import { ProjectBriefingCard } from "./ProjectBriefingCard";

const liveProps = {
  meetingId: "current", selection: null, askSelectionNonce: 0, currentTopic: null, followUp: null,
  openQuestions: [], suggestions: [], decisionCandidates: [], actionItems: [], risks: [],
  onEvidence: vi.fn(), onFeedback: vi.fn(), onFactStatus: vi.fn(), onMessage: vi.fn(),
};

const span = {
  source_type: "document", source_id: "span", project_id: "p", document_id: "doc", source_meeting_id: "previous",
  title: "发布评审", version_id: "version", version: 2, content_hash: "hash", context_revision: 3,
  retrieval_mode: "fts5_span", locator: { paragraph: 1 }, quote: "评审原文",
};
const summary = {
  ...span, source_id: "summary", retrieval_mode: "document_summary", summary_source: "extractive",
  locator: { type: "document_summary" }, quote: "评审摘要",
};
const decision = {
  ...span, source_id: "state", source_type: "project_state", retrieval_mode: "project_state", title: "已确认决策",
  document_id: null, source_meeting_id: null, locator: { type: "project_state", kind: "decision" }, quote: "周五发布",
};
const threads = [{ thread_id: "t", title: "项目提问", messages: [{
  message_id: "a", thread_id: "t", meeting_id: "current", role: "assistant", status: "completed",
  evidence_status: "stale", scope: "project", content: "按计划发布", evidence: [span, summary, decision],
}] }];

const briefing = {
  project: { id: "p", name: "发布" }, meeting_count: 2, needs_review_count: 0,
  latest_meeting: { meeting_id: "current", title: "正在开会" }, confirmed_decisions: [], open_action_items: [],
  key_documents: [{ source_meeting_id: "previous", summary_text: "上次评审结果" }],
};

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

it("reads the previous meeting rather than echoing the current one when opening the live goals tab", async () => {
  const fetcher = vi.fn(async (path: string) => Response.json(path.endsWith("/briefing") ? briefing : {
    items: [briefing.latest_meeting, { meeting_id: "previous", title: "首次评审" }], has_more: false,
  }));
  vi.stubGlobal("fetch", fetcher);
  const api = { getAskThreads: async () => [], getChapters: async () => [], listNotes: async () => [] } as unknown as MeetingApi;
  const knowledge = {
    getMeetingContext: async () => ({ projectId: "p", folderId: null, documentIds: null, revision: 1 }),
    listProjects: async () => ({ items: [briefing.project] }), listFolders: async () => ({ items: [] }),
  } as unknown as KnowledgeApi;
  render(<AiWorkspace {...liveProps} api={api} knowledgeApi={knowledge} />);
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("tab", { name: "会议目标" }));
  expect(await screen.findByText("上次会议 · 首次评审")).toBeVisible();
  expect(screen.getByText("上次评审结果")).toBeVisible();
  expect(fetcher.mock.calls.map(([path]) => path)).toEqual([
    "/v2/knowledge/projects/p/briefing", "/v2/knowledge/projects/p/meetings?limit=2",
  ]);
});

it("cancels superseded requests and permits retry without starting an AI request", async () => {
  const fetcher = vi.fn().mockImplementationOnce(() => new Promise(() => {}))
    .mockResolvedValueOnce(Response.json({}, { status: 503 })).mockResolvedValueOnce(Response.json(briefing));
  vi.stubGlobal("fetch", fetcher);
  const view = render(<ProjectBriefingCard projectId="other" />);
  view.rerender(<ProjectBriefingCard projectId="p" />);
  expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true);
  fireEvent.click(await screen.findByRole("button", { name: "重新加载" }));
  expect(await screen.findByText("暂无未完成待办")).toBeVisible();
  expect(fetcher.mock.calls.every(([path, options]) => path.endsWith("/briefing") && options.method === "GET")).toBe(true);
});

it.each(["live", "review"])("renders inline citation badges in %s, including historical project state without a document", async (view) => {
  const fetcher = vi.fn(async () => Response.json({ threads }));
  vi.stubGlobal("fetch", fetcher);
  const http = new HttpMeetingApi();
  const api = {
    getAskThreads: http.getAskThreads.bind(http), getChapters: async () => [], listNotes: async () => [],
  } as unknown as MeetingApi;
  if (view === "live") {
    render(<AiWorkspace {...liveProps} api={api} />);
    fireEvent.click(screen.getByRole("tab", { name: "询问 AI" }));
  } else {
    render(<ReviewAskHistory meetingId="current" api={api} onEvidence={vi.fn()} />);
  }
  const original = await screen.findByRole("button", { name: "资料原文 · 发布评审 v2" });
  fireEvent.click(original);
  expect(original).toHaveAttribute("aria-expanded", "true");
  const quote = document.getElementById(original.getAttribute("aria-controls")!);
  expect(quote).toHaveTextContent("评审原文");
  fireEvent.click(screen.getByRole("button", { name: "资料摘要 · 发布评审 v2" }));
  expect(quote).toHaveTextContent("摘录摘要 · 历史引用，已过期");
  expect(quote).toHaveTextContent("评审摘要");
  const state = screen.getByRole("button", { name: "项目决策" });
  fireEvent.click(state);
  expect(quote).toHaveTextContent("周五发布");
  fireEvent.click(state);
  expect(quote).not.toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("preserves the source, version, retrieval mode and null provenance on round trip", () => {
  for (const value of [span, summary, decision]) {
    expect(serializeDocumentSource(parseDocumentSourceEvidence(value))).toEqual(value);
  }
});
