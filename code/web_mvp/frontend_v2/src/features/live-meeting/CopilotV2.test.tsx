import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { HttpMeetingApi, type MeetingApi } from "../../api/client";
import { parseMeetingEvent, parseMeetingSnapshot } from "../../api/schema";
import type { MeetingViewState } from "../../domain/events";
import { createInitialMeetingState, meetingReducer } from "../../domain/reducer";
import { parseCopilotDelta } from "../../domain/copilotV2";
import { AiWorkspace } from "./AiWorkspace";

const meetingId = "release";
const span = {
  source_type: "document", source_id: "source", project_id: "p", document_id: "d",
  title: "发布计划", version_id: "v1", version: 1, content_hash: "hash", context_revision: 1,
  retrieval_mode: "fts5_span", locator: { paragraph: 1 }, quote: "先向 5% 用户开放灰度。",
};
const transcript = {
  source_type: "transcript", segment_id: "s", transcript_seq: 7,
  start_ms: 10_000, end_ms: 12_000, quote: "周三灰度先给多少用户？",
};
const card = {
  id: "c1", job_id: "j1", kind: "knowledge_hit", headline: "周三灰度范围", body: "首批开放 5%。",
  grounding_mode: "grounded", evidence: [span, transcript],
};
const delivered = { status: "delivered", job_id: "j1", latency_ms: 1831, tool_calls: 1, tokens: 1050, card };
const active = { enabled: true, latest: null, cards: [] };
const initial = createInitialMeetingState(meetingId);

function snapshot(copilot: unknown, state = initial, seq = 1) {
  return meetingReducer(state, {
    type: "snapshot.received", receivedAtMs: 100,
    snapshot: parseMeetingSnapshot({
      meeting_id: meetingId, last_seq: seq, segments: [], suggestions: [], copilot_v2: copilot,
    }),
  });
}

function event(state: MeetingViewState, payload: unknown, seq = state.lastSeq + 1, id = meetingId) {
  const item = parseMeetingEvent({
    meeting_id: id, seq, event_id: `e${seq}`, type: "copilot_v2.status", payload,
    aggregate_type: "meeting", aggregate_id: id, occurred_at_ms: 100, idempotency_key: `pi:${seq}`,
  });
  return meetingReducer(state, { type: "events.received", events: [item], receivedAtMs: 200 });
}

function view(state: MeetingViewState, api: Partial<MeetingApi> = {}, onEvidence = vi.fn(), captureInactive = false) {
  return <AiWorkspace captureInactive={captureInactive} meetingId={meetingId} copilotV2={state.copilotV2} api={api as MeetingApi}
    selection={null} askSelectionNonce={0} currentTopic={null} followUp={null}
    openQuestions={[]} suggestions={[]} decisionCandidates={[]} actionItems={[]} risks={[]}
    onEvidence={onEvidence} onFeedback={vi.fn()} onFactStatus={vi.fn()} onMessage={vi.fn()} />;
}

afterEach(() => {
  sessionStorage.clear();
  vi.unstubAllGlobals();
});

it("requires an explicitly enabled meeting snapshot and revokes the panel on opt-out", async () => {
  const disabled = event(snapshot(undefined), delivered);
  expect(disabled.copilotV2).toBeUndefined();
  expect(snapshot({ ...active, enabled: false }).copilotV2).toBeUndefined();
  const ui = render(view(disabled));
  expect(await screen.findByRole("tab", { name: "实时副驾" })).toBeVisible();
  expect(screen.queryByRole("group", { name: "请求副驾建议" })).not.toBeInTheDocument();
  const enabled = snapshot(active, disabled, 3);
  ui.rerender(view(enabled));
  expect(screen.getByRole("tab", { name: "实时副驾" })).toBeVisible();
  ui.rerender(view(snapshot(undefined, enabled, 4)));
  expect(screen.getAllByRole("tab")).toHaveLength(2);
  expect(screen.queryByRole("group", { name: "请求副驾建议" })).not.toBeInTheDocument();
});

it("never reports listening without capture and keeps manual questions available", async () => {
  const state = snapshot(active);
  const api = { requestCopilot: vi.fn().mockResolvedValue("manual") };
  const ui = render(view(state, api, vi.fn(), true));
  expect(await screen.findByText("等待收音，可手动提问")).toBeVisible();
  expect(screen.queryByText("副驾聆听中")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "帮我组织回应" })).toBeEnabled();
  ui.rerender(view(state, api));
  expect(screen.getByText("副驾聆听中")).toBeVisible();
});

it("honors the meeting auto-suggestion policy and keeps manual shortcuts usable", async () => {
  const state = snapshot({ ...active, automatic: false });
  const api = { requestCopilot: vi.fn().mockResolvedValue("manual") };
  const ui = render(view(state, api));
  expect(await screen.findByText("自动建议已关闭")).toBeVisible();
  expect(screen.queryByText("副驾聆听中")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "帮我组织回应" })).toBeEnabled();
  ui.rerender(view(event(state, { ...delivered, trigger_type: "user_request" }), api));
  expect(screen.getByText("最近建议耗时 1.8s")).toBeVisible();
  expect(screen.getByText(card.body)).toBeVisible();
});

it("updates status in place, preserves delivered cards through quiet and error events and ignores stale data", async () => {
  const state = snapshot(active);
  const ui = render(view(state));
  expect(await screen.findByText("副驾聆听中")).toBeVisible();
  ui.rerender(view(event(state, { status: "listening", trigger_type: "user_request" })));
  expect(screen.getByText("正在整理建议…")).toBeVisible();
  ui.rerender(view(event(state, { status: "looking_up_knowledge" })));
  expect(screen.getByText("正在查项目资料…")).toBeVisible();
  const hit = event(state, delivered);
  ui.rerender(view(hit));
  expect(screen.getByText("最近建议耗时 1.8s")).toBeVisible();
  expect(screen.getByTitle("工具 1 次 · 1050 tokens")).toBeVisible();
  const quiet = event(hit, { status: "quiet", quiet_reason: "闲聊寒暄" });
  ui.rerender(view(quiet));
  expect(screen.getByText("本轮未打断 · 闲聊寒暄")).toBeVisible();
  ui.rerender(view(event(quiet, { status: "error", error: "AI 响应超时" })));
  expect(screen.getByText("AI 响应超时")).toBeVisible();
  expect(screen.getByText(card.body)).toBeVisible();
  expect(snapshot(active, quiet, 1).copilotV2).toEqual(quiet.copilotV2);
  expect(event(quiet, delivered, 4, "other").copilotV2).toEqual(quiet.copilotV2);
  expect(event(quiet, delivered).copilotV2?.cards).toHaveLength(1);
});

it("restores three latest cards, collapses older suggestions and keeps malformed sources as reference advice", async () => {
  const risk = { ...card, id: "r", job_id: "jr", kind: "action_risk", body: "录音失败应停止灰度。", evidence: [{}] };
  const reply = { ...card, id: "q", job_id: "jq", kind: "suggested_reply", body: "确认检查人。", speakable_line: "备份由谁检查？",
    evidence: [{ source_type: "document", source_id: "missing" }] };
  const answer = { ...card, id: "a", job_id: "ja", kind: "deep_answer" };
  render(view(snapshot({ ...active, latest: delivered, cards: [card, answer, reply, risk] })));
  expect(await screen.findByText("资料速递")).toBeVisible();
  expect(screen.getByText("组织回应")).toBeVisible();
  expect(screen.getByText("深度解答")).toBeVisible();
  expect(screen.getByText("参考建议")).toBeVisible();
  expect(screen.getByText(reply.speakable_line)).toBeVisible();
  expect(screen.queryByText("风险待办")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /查看更早建议（1）/ }));
  expect(screen.getByText("风险待办")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /收起更早建议/ }));
  expect(screen.getAllByRole("article")).toHaveLength(3);
});

it("groups excerpts by document and version without dropping transcript or unrelated sources", () => {
  const second = "张明负责核验。";
  const evidence = [
    span, transcript, { ...span, source_id: "copy" }, { ...span, source_id: "second", quote: second },
    { ...span, source_id: "next", version: 2, version_id: "v2", quote: "第二版" },
    { ...span, source_id: "other", document_id: "another", title: "同项目其他资料" },
    { ...span, source_id: "state", source_type: "project_state", title: "项目状态", retrieval_mode: "project_state" },
  ];
  const onEvidence = vi.fn();
  render(view(snapshot({ ...active, cards: [{ ...card, evidence }] }), {}, onEvidence));
  const button = screen.getByRole("button", { name: "资料原文 · 发布计划 v1（2 处）" });
  expect(screen.getAllByRole("button", { name: /^资料原文/ })).toHaveLength(4);
  expect(screen.queryByText(span.quote)).not.toBeInTheDocument();
  fireEvent.click(button);
  expect(screen.getByText(span.quote)).toBeVisible();
  expect(screen.getByText(second)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "资料原文 · 发布计划 v2" }));
  expect(screen.getByText("第二版")).toBeVisible();
  expect(screen.queryByText(second)).not.toBeInTheDocument();
  expect(button).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(screen.getByRole("button", { name: "会议原话 · 00:10" }));
  expect(onEvidence).toHaveBeenCalledWith(transcript.segment_id);
});

it("expands knowledge quotes, jumps to transcript and saves a note with both sources only once", async () => {
  const onEvidence = vi.fn();
  const createNote = vi.fn(async (id, input) => ({ ...input, status: "active", meetingId: id }));
  render(view(event(snapshot(active), delivered), { createNote }, onEvidence));
  fireEvent.click(await screen.findByRole("button", { name: "资料原文 · 发布计划 v1" }));
  expect(screen.getByText(span.quote)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "会议原话 · 00:10" }));
  expect(onEvidence).toHaveBeenCalledWith("s");
  fireEvent.click(screen.getByRole("button", { name: "存为笔记" }));
  expect(await screen.findByRole("button", { name: "已存笔记" })).toBeDisabled();
  expect(createNote).toHaveBeenCalledWith(meetingId, expect.objectContaining({
    body: expect.stringContaining(span.quote), sourceKind: "manual",
    evidence: [expect.objectContaining({ segmentId: "s", quote: transcript.quote })],
  }));
  expect(createNote).toHaveBeenCalledTimes(1);
});

it("keeps note saving retryable and restores a saved card when the panel reopens", async () => {
  const createNote = vi.fn().mockRejectedValueOnce(new Error("temporary")).mockImplementationOnce(
    async (id, input) => ({ ...input, status: "active", meetingId: id }),
  );
  render(view(event(snapshot(active), delivered), { createNote }));
  fireEvent.click(await screen.findByRole("button", { name: "存为笔记" }));
  expect(await screen.findByText("笔记保存失败，请重试。")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "存为笔记" }));
  expect(await screen.findByRole("button", { name: "已存笔记" })).toBeDisabled();
  fireEvent.click(screen.getByRole("tab", { name: "询问 AI" }));
  fireEvent.click(screen.getByRole("tab", { name: "实时副驾" }));
  expect(screen.getByRole("button", { name: "已存笔记" })).toBeDisabled();
  expect(createNote).toHaveBeenCalledTimes(2);
});

it("submits all four prompts immediately through the copilot endpoint", async () => {
  const fetcher = vi.fn<(path: string, init: RequestInit) => Promise<Response>>(
    async () => Response.json({ job: { id: "manual" } }, { status: 202 }),
  );
  vi.stubGlobal("fetch", fetcher);
  const api = new HttpMeetingApi();
  render(view(snapshot(active), { requestCopilot: api.requestCopilot.bind(api) }));
  for (const prompt of ["我刚错过了什么", "我可以问什么", "帮我组织回应", "解释刚说的内容"]) {
    const button = await screen.findByRole("button", { name: prompt });
    fireEvent.click(button);
    await waitFor(() => expect(button).toBeEnabled());
    const [path, init] = fetcher.mock.calls.at(-1)!;
    expect(path).toBe("/v2/meetings/release/coach/requests");
    expect(JSON.parse(String(init.body))).toEqual({ request: prompt });
    expect(new Headers(init.headers).get("Idempotency-Key")).toBeTruthy();
    expect(init.method).toBe("POST");
  }
  expect(fetcher).toHaveBeenCalledTimes(4);
});

it("keeps a failed request retryable and never prints raw provider errors", async () => {
  const requestCopilot = vi.fn().mockRejectedValueOnce(new Error("private details")).mockResolvedValueOnce("j");
  render(view(snapshot(active), { requestCopilot }));
  const button = await screen.findByRole("button", { name: "我可以问什么" });
  fireEvent.click(button);
  expect(await screen.findByText("请求未发送成功，请重试")).toBeVisible();
  expect(screen.queryByText("private details")).not.toBeInTheDocument();
  fireEvent.click(button);
  await waitFor(() => expect(button).toBeEnabled());
  expect(requestCopilot).toHaveBeenCalledTimes(2);
  expect(requestCopilot.mock.calls[0][2]).toEqual(requestCopilot.mock.calls[1][2]);
});

const chunkDetails = {
  time_range_ms: { start_ms: 190000, end_ms: 245000 }, user_request: "什么是幂等？",
  job_id: "j1", kind: "concept_explain", headline: "幂等重试",
};

function append(state: MeetingViewState, delta: string, jobId = "j1", id = meetingId) {
  const chunk = parseCopilotDelta({
    meeting_id: id, type: "copilot_v2.delta", payload: { ...chunkDetails, delta, job_id: jobId },
  }, id)!;
  return meetingReducer(state, { type: "copilot.delta", meetingId: id, chunk });
}

it("streams Markdown across polling snapshots without advancing the durable cursor or replacing the card node", async () => {
  const start = snapshot(active);
  const first = append(start, "**避免**");
  expect(first.lastSeq).toBe(start.lastSeq);
  expect(append(first, "误入", "j1", "another")).toBe(first);
  const ui = render(view(first));
  expect(await screen.findByText("正在生成…")).toBeVisible();
  const node = screen.getByRole("article");
  expect(node).toHaveAttribute("aria-busy", "true");
  expect(screen.getByText("03:10–04:05")).toBeVisible();
  expect(screen.getByText("概念科普")).toBeVisible();
  expect(screen.getByText("避免").tagName).toBe("STRONG");
  const middle = append(snapshot(active, first), " 重复扣款\n\n- 传 `id`");
  ui.rerender(view(middle));
  expect(screen.getByRole("listitem")).toHaveTextContent("传 id");
  expect(screen.getByText("id").tagName).toBe("CODE");
  const body = "**避免** 重复扣款\n\n- 传 `id`\n\n> 先查状态";
  const last = event(middle, { ...delivered, card: { ...card, ...chunkDetails, body } });
  expect(last.copilotV2?.cards[0].userRequest).toBe(chunkDetails.user_request);
  ui.rerender(view(last));
  expect(screen.getByRole("article")).toBe(node);
  expect(node).toHaveAttribute("aria-busy", "false");
  expect(screen.getByText("先查状态").tagName).toBe("P");
  expect(node.querySelector("blockquote")).toHaveTextContent("先查状态");
  expect(append(last, "late")).toBe(last);
});

it("keeps concurrent jobs separate and drops interrupted chunks until durable delivery", () => {
  const first = append(append(append(snapshot(active), "一"), "二", "j2"), " 三");
  expect(first.copilotV2?.streamingCards?.map((item) => item.body)).toEqual(["二", "一 三"]);
  const second = event(first, { job_id: "j2", status: "error" });
  expect(second.copilotV2?.streamingCards?.map((item) => item.body)).toEqual(["一 三"]);
  const lost = meetingReducer(second, { type: "connection.changed", connection: "reconnecting" });
  expect(append(lost, "中间部分丢失")).toBe(lost);
  const restored = snapshot({ ...active, cards: [card], latest: delivered }, lost, 4);
  expect(restored.copilotV2?.cards).toHaveLength(1);
  expect(restored.copilotV2?.streamingCards).toHaveLength(0);
});

it("retains all kinds and over sixty delivered cards on opt out, with read-only controls", async () => {
  const kinds = ["deep_answer", "concept_explain", "catch_up", "follow_up_questions", "suggested_reply", "knowledge_hit", "action_risk"];
  const cards = Array.from({ length: 70 }, (_, n) => ({ ...card, id: String(n), job_id: String(n), kind: kinds[n % 7] }));
  const state = snapshot({ enabled: false, automatic: true, cards });
  expect(state.copilotV2?.cards).toHaveLength(70);
  expect(state.copilotV2?.automatic).toBe(false);
  expect(state.copilotV2?.enabled).toBe(false);
  expect(append(state, "旧事件")).toBe(state);
  render(view(state));
  fireEvent.click(await screen.findByRole("tab", { name: "实时副驾" }));
  expect(screen.queryByRole("switch", { name: "自动建议" })).not.toBeInTheDocument();
  expect(screen.getByText("错过速览")).toBeVisible();
  expect(screen.getByText("查看更早建议（67）")).toBeVisible();
  expect(screen.queryByText("00:00–00:00")).not.toBeInTheDocument();
});

it("switches the meeting policy via PATCH and submits an inline free question when paused", async () => {
  const fetcher = vi.fn(async (_path: string, init: RequestInit) => Response.json(
    init.method === "PATCH" ? { meeting_id: meetingId, automatic: false } : { job: { id: "free" } },
  ));
  vi.stubGlobal("fetch", fetcher);
  const api = new HttpMeetingApi();
  render(view(snapshot(active), {
    requestCopilot: api.requestCopilot.bind(api), setCopilotAutomatic: api.setCopilotAutomatic.bind(api),
  }));
  const toggle = await screen.findByRole("switch", { name: "自动建议" });
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle).not.toBeChecked());
  expect(fetcher.mock.calls[0][0]).toBe("/v2/meetings/release/coach/automatic");
  expect(JSON.parse(String(fetcher.mock.calls[0][1].body))).toEqual({ automatic: false });
  const field = screen.getByRole("textbox", { name: "直接问副驾" });
  fireEvent.change(field, { target: { value: "请解释幂等" } });
  fireEvent.submit(field.closest("form")!);
  await waitFor(() => expect(field).toHaveValue(""));
  expect(fetcher.mock.calls[1][0]).toBe("/v2/meetings/release/coach/requests");
  expect(JSON.parse(String(fetcher.mock.calls[1][1].body))).toEqual({ request: "请解释幂等" });
});

it("renders another metadata header within one answer as a subtitle, not a fabricated citation", () => {
  const body = "第一部分\n\n---\n\n@@CARD kind=deep_answer headline=隔离故障 refs=K8\n- **保留原文**";
  const ui = render(view(snapshot({ ...active, cards: [{ ...card, body }] })));
  expect(screen.getByRole("heading", { name: "隔离故障" })).toBeVisible();
  expect(screen.getByText("保留原文").tagName).toBe("STRONG");
  expect(ui.container.textContent).not.toMatch(/@@CARD|refs=K8/);
  expect(ui.container.querySelectorAll(".copilot-v2__card")).toHaveLength(1);
});

it("removes a truncated metadata suffix from both streaming and stored titles", () => {
  const headline = "灰度熔断与幂等重试 <br>re";
  const delta = parseCopilotDelta({ meeting_id: meetingId, type: "copilot_v2.delta",
    payload: { ...card, headline, delta: "要点" } }, meetingId);
  const saved = snapshot({ ...active, cards: [{ ...card, headline }] });
  expect(delta?.headline).toBe("灰度熔断与幂等重试");
  expect(saved.copilotV2?.cards[0].headline).toBe(delta?.headline);
});

it("hides inline protocol refs in suggestions without deleting ordinary project IDs", () => {
  const body = "首批 **5%**（refs=K1）。张明负责[refs=T2, K2]。保留 K1 设备与 T1 计划。";
  const ui = render(view(snapshot({ ...active, cards: [{ ...card, body }] })));
  const markdown = ui.container.querySelector(".copilot-v2__markdown");
  expect(markdown?.textContent).toBe("首批 5%。张明负责。保留 K1 设备与 T1 计划。");
  expect(screen.getByText("5%").tagName).toBe("STRONG");
});
