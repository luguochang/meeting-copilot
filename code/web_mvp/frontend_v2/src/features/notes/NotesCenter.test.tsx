import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpMeetingApi, type MeetingApi } from "../../api/client";
import type { KnowledgeApi } from "../../api/knowledge";
import type { MeetingNote } from "../../domain/events";
import { NotesCenter } from "./NotesCenter";

vi.mock("../settings/ProviderSettingsControl", () => ({ ProviderSettingsControl: () => null }));
afterEach(() => vi.unstubAllGlobals());

function note(): MeetingNote {
  return {
    noteId: "note-1",
    meetingId: "meeting-1",
    title: "发布风险",
    body: "周五前关闭风险项。",
    sourceKind: "selection",
    sourceMessageId: null,
    version: 1,
    status: "active",
    createdAtMs: 1,
    updatedAtMs: 2,
    evidence: [{
      ordinal: 0,
      meetingId: "meeting-1",
      segmentId: "segment-1",
      transcriptSeq: 3,
      startMs: 65_000,
      endMs: 67_000,
      quote: "风险项需要在周五前关闭。",
    }],
  };
}

it("counts attachment citations in a saved answer's original sources after archiving and reopening it", async () => {
  let current: MeetingNote = { ...note(), sourceKind: "ask_ai", sourceMessageId: "answer", evidence: [],
    sourceEvidence: [{ sourceType: "meeting_attachment", sourceId: "span", setId: "set", meetingId: "meeting-1", attachmentId: "attachment",
      title: "预算附件", versionId: "v1", version: 1, contentHash: "hash", locator: { paragraph: 1 }, quote: "预算已核对", contextRevision: 1 }] };
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }),
    listNotes: vi.fn(async (query) => query.status === current.status ? [current] : []),
    updateNote: vi.fn(async (_id, _version, changes) => {
      current = { ...current, ...changes, version: current.version + 1 };
      return current;
    }) } as unknown as MeetingApi;
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "归档笔记" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "归档笔记" })).toBeNull());
  fireEvent.click(screen.getByRole("button", { name: "已归档" }));
  await screen.findByRole("button", { name: "恢复笔记" });
  const info = within(screen.getByRole("region", { name: "笔记依据" }));
  expect(info.getByRole("heading", { name: "原文依据 · 1 条" })).toBeVisible();
  fireEvent.click(info.getByText("查看全部依据 · 1 条"));
  expect(info.getByRole("button", { name: /预算附件 · 第 1 版/ })).toBeVisible();
  expect(screen.queryByRole("complementary", { name: "笔记信息" })).toBeNull();
});

it("autosaves title and body through the actual HttpMeetingApi instance", async () => {
  let current = { note_id: "note-1", meeting_id: "meeting-1", title: "发布风险", body: "周五前关闭风险项。", source_kind: "ask_ai", version: 1, status: "active", evidence: [] };
  const jsonResponse = (value: unknown) => new Response(JSON.stringify(value), { status: 200, headers: { "content-type": "application/json" } });
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (path === "/v2/meetings") return jsonResponse({ meetings: [] });
    if (path === "/v2/notes/page") return jsonResponse({ items: [current], next_cursor: null, has_more: false });
    if (path === "/v2/notes/note-1" && init?.method === "PATCH") {
      const changes = JSON.parse(String(init.body));
      expect(changes.expected_version).toBe(current.version);
      current = { ...current, title: changes.title, body: changes.body, version: current.version + 1 };
      return jsonResponse({ note: current });
    }
    throw new Error(`Unexpected note request: ${path}`);
  });
  vi.stubGlobal("fetch", fetcher);
  const api = new HttpMeetingApi("http://localhost:8768");
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />);
  const title = await screen.findByRole("textbox", { name: "笔记标题" });
  const body = screen.getByRole("textbox", { name: "笔记正文" });
  await waitFor(() => {
    expect(title).toHaveValue("发布风险");
    expect(body).toHaveValue("周五前关闭风险项。");
  });
  fireEvent.change(title, { target: { value: "权益与通知重试边界（模拟验收）" } });
  fireEvent.change(body, { target: { value: "需要明确通知重试是否影响订单成功。" } });
  expect(await screen.findByText("已保存", {}, { timeout: 1800 })).toBeVisible();
  expect(current).toMatchObject({ title: "权益与通知重试边界（模拟验收）", body: "需要明确通知重试是否影响订单成功。", version: 2 });
  expect(screen.queryByText(/reading 'request'/)).not.toBeInTheDocument();
});

it("explains how first-time users save meeting answers and provides the existing meeting navigation", async () => {
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }), listNotes: vi.fn().mockResolvedValue([]), createNote: vi.fn() } as unknown as MeetingApi;
  const openMeetings = vi.fn();
  render(<NotesCenter api={api} onOpenMeetings={openMeetings} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />);
  expect(await screen.findByText("收藏会中副驾建议、划词摘录，或随时新建一条笔记。")).toBeVisible();
  expect(screen.getByRole("button", { name: "新建笔记" })).toBeEnabled();
  expect(screen.queryByText("笔记信息")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "会议记录" }));
  expect(openMeetings).toHaveBeenCalledOnce();
  expect(api.createNote).not.toHaveBeenCalled();
});

it("searches, autosaves and jumps from a note to transcript evidence without playback", async () => {
  let current = note();
  const api = {
    listMeetings: vi.fn(async () => ({ meetings: [{
      meetingId: "meeting-1",
      title: "发布周会",
      phase: "ended" as const,
      startedAtMs: 1,
      endedAtMs: 2,
      createdAtMs: 1,
      updatedAtMs: 2,
      segmentCount: 3,
      suggestionCount: 0,
      audioDurationMs: 0,
      hasMinutes: false,
    }] })),
    listNotes: vi.fn(async () => [current]),
    updateNote: vi.fn(async (_noteId, _version, changes) => {
      current = { ...current, ...changes, version: current.version + 1 };
      return current;
    }),
    deleteNote: vi.fn(async () => ({ ...current, status: "deleted" as const })),
  } as unknown as MeetingApi;
  const onOpenEvidence = vi.fn();

  render(
    <NotesCenter
      api={api}
      onOpenMeetings={vi.fn()}
      onOpenMeeting={vi.fn()}
      onOpenEvidence={onOpenEvidence}
    />,
  );

  expect(await screen.findByRole("button", { name: /发布风险/ })).toBeVisible();
  const bodyInput = screen.getByRole("textbox", { name: "笔记正文" });
  await waitFor(() => expect(bodyInput).toHaveValue("周五前关闭风险项。"));
  fireEvent.change(bodyInput, {
    target: { value: "周五前关闭风险项，负责人待确认。" },
  });
  await waitFor(() => expect(api.updateNote).toHaveBeenCalledWith(
    "note-1",
    1,
    expect.objectContaining({ body: "周五前关闭风险项，负责人待确认。" }),
  ), { timeout: 2_000 });
  expect(await screen.findByText("已保存")).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: /风险项需要在周五前关闭/ }));
  expect(onOpenEvidence).toHaveBeenCalledWith("meeting-1", "segment-1");
});
it("uses opaque note pagination beyond the former 300-row limit and resets it on search", async () => {
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }), listNotesPage: vi.fn().mockResolvedValueOnce({ items: [note()], nextCursor: "opaque+/=", hasMore: true }).mockResolvedValue({ items: [{ ...note(), noteId: "note-501", title: "第501条笔记" }], nextCursor: null, hasMore: false }) } as unknown as MeetingApi;
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />); await waitFor(() => expect(screen.getByRole("button", { name: "下一页笔记" })).toBeEnabled()); fireEvent.click(screen.getByRole("button", { name: "下一页笔记" })); await screen.findByRole("button", { name: /第501条笔记/ }); expect(api.listNotesPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 50, cursor: "opaque+/=" }), expect.any(AbortSignal)); fireEvent.change(screen.getByRole("textbox", { name: "搜索笔记" }), { target: { value: "新的检索" } }); await waitFor(() => expect(api.listNotesPage).toHaveBeenLastCalledWith(expect.objectContaining({ query: "新的检索", cursor: null }), expect.any(AbortSignal)));
});
it("serializes autosaves and preserves typing made while an older save is in flight", async () => {
  let release: ((value: MeetingNote) => void) | null = null;
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }), listNotes: vi.fn().mockResolvedValue([note()]), updateNote: vi.fn().mockImplementationOnce(() => new Promise<MeetingNote>((resolve) => { release = resolve; })).mockResolvedValue({ ...note(), version: 3, body: "后续编辑" }) } as unknown as MeetingApi;
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />); const field = await screen.findByRole("textbox", { name: "笔记正文" }); fireEvent.change(field, { target: { value: "上一轮保存" } }); await waitFor(() => expect(api.updateNote).toHaveBeenCalledTimes(1), { timeout: 1500 }); fireEvent.change(field, { target: { value: "后续编辑" } }); await act(async () => { release!({ ...note(), version: 2, body: "上一轮保存" }); }); expect(field).toHaveValue("后续编辑"); await waitFor(() => expect(api.updateNote).toHaveBeenLastCalledWith("note-1", 2, expect.objectContaining({ body: "后续编辑" })), { timeout: 1500 }); expect(field).toHaveValue("后续编辑");
});
it("preserves a conflicted note and explicitly compares the latest revision before retry", async () => {
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }), listNotes: vi.fn().mockResolvedValue([note()]), getNote: vi.fn().mockResolvedValue({ ...note(), version: 2, body: "别人最新保存" }), updateNote: vi.fn().mockRejectedValueOnce(new Error("笔记已更新" )).mockResolvedValue({ ...note(), version: 3, body: "我的内容" }) } as unknown as MeetingApi;
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />); const field = await screen.findByRole("textbox", { name: "笔记正文" }); fireEvent.change(field, { target: { value: "我的内容" } }); fireEvent.click(await screen.findByRole("button", { name: "读取最新版本，保留我的编辑" }, { timeout: 1500 })); await screen.findByText(/最新已保存内容：发布风险.*别人最新保存/); expect(field).toHaveValue("我的内容"); expect(api.updateNote).toHaveBeenCalledTimes(1); fireEvent.click(screen.getByRole("button", { name: "确认按我的编辑继续保存" })); await waitFor(() => expect(api.updateNote).toHaveBeenLastCalledWith("note-1", 2, expect.objectContaining({ body: "我的内容" })), { timeout: 1500 });
});

it("guards the consolidated evidence link while a note is dirty or saving", async () => {
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }),
    listNotes: vi.fn().mockResolvedValue([note()]), updateNote: vi.fn(() => new Promise(() => {})) } as unknown as MeetingApi;
  const onOpenEvidence = vi.fn();
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={onOpenEvidence} />);
  const body = await screen.findByRole("textbox", { name: "笔记正文" });
  fireEvent.change(body, { target: { value: "保留这句话" } });
  fireEvent.click(screen.getByRole("button", { name: /风险项需要在周五前关闭/ }));
  expect(onOpenEvidence).not.toHaveBeenCalled();
  await screen.findByText("正在保存", {}, { timeout: 1800 });
  fireEvent.click(screen.getByRole("button", { name: /风险项需要在周五前关闭/ }));
  expect(onOpenEvidence).not.toHaveBeenCalled();
  expect(body).toHaveValue("保留这句话");
});

it("pauses autosaves after 409 and lets the writer explicitly keep the newer note", async () => {
  const conflict = Object.assign(new Error("笔记已更新"), { status: 409 });
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }), listNotes: vi.fn().mockResolvedValue([note()]),
    getNote: vi.fn().mockResolvedValue({ ...note(), version: 2, body: "标签二保存的内容" }),
    updateNote: vi.fn().mockRejectedValue(conflict) } as unknown as MeetingApi;
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />);
  const body = await screen.findByRole("textbox", { name: "笔记正文" });
  fireEvent.change(body, { target: { value: "标签一" } });
  const latest = await screen.findByRole("button", { name: "采用最新版本" }, { timeout: 2000 });
  expect(screen.getByText(/标签二保存的内容/)).toBeVisible();
  fireEvent.change(body, { target: { value: "标签一继续写" } });
  expect(body).toHaveValue("标签一继续写");
  fireEvent.click(latest);
  expect(body).toHaveValue("标签二保存的内容");
  expect(api.updateNote).toHaveBeenCalledTimes(1);
});

it("flushes before switching notes and waits for the server revision before navigating", async () => {
  const second = { ...note(), noteId: "note-2", title: "跟进安排", body: "核对发布窗口。" };
  let finish!: (saved: MeetingNote) => void;
  const updateNote = vi.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce({ ...second, version: 2, body: "立即保存" });
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }),
    listNotes: vi.fn().mockResolvedValue([note(), second]), updateNote } as unknown as MeetingApi;
  const onOpenMeeting = vi.fn();
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={onOpenMeeting} onOpenEvidence={vi.fn()} />);
  const field = await screen.findByRole("textbox", { name: "笔记正文" });
  fireEvent.change(field, { target: { value: "切换前编辑" } });
  fireEvent.click(screen.getByRole("button", { name: /跟进安排/ }));
  expect(updateNote).toHaveBeenCalledWith("note-1", 1, { title: note().title, body: "切换前编辑" });
  expect(field).toHaveValue("切换前编辑");
  await act(async () => finish({ ...note(), body: "切换前编辑", version: 2 }));
  await waitFor(() => expect(field).toHaveValue(second.body));
  fireEvent.change(field, { target: { value: "立即保存" } });
  fireEvent.click(document.querySelector(".note-meeting-link")!);
  expect(updateNote).toHaveBeenCalledTimes(2);
  await waitFor(() => expect(onOpenMeeting).toHaveBeenCalledWith(second.meetingId));
});

it("stays on the unsaved draft when immediate save fails", async () => {
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }),
    listNotes: vi.fn().mockResolvedValue([note()]), updateNote: vi.fn().mockRejectedValue(new Error("写入失败")) } as unknown as MeetingApi;
  const onOpenMeeting = vi.fn();
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={onOpenMeeting} onOpenEvidence={vi.fn()} />);
  const field = await screen.findByRole("textbox", { name: "笔记正文" });
  fireEvent.change(field, { target: { value: "未落盘" } });
  fireEvent.click(document.querySelector(".note-meeting-link")!);
  expect(await screen.findByText("写入失败")).toBeVisible();
  expect(onOpenMeeting).not.toHaveBeenCalled();
  expect(field).toHaveValue("未落盘");
});


it("creates an independent note in the two-column editor, paginates only when needed and saves the title first", async () => {
  const deleted = { note_id: "old", meeting_id: null, source_kind: "manual", title: "历史记录", body: "内容", version: 1 };
  const fresh = { ...deleted, note_id: "independent", title: "未命名笔记", body: "", standalone: true };
  const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
  let created = false;
  const fetcher = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(url)).pathname;
    if (path === "/v2/meetings") return json({ meetings: [] });
    if (path === "/v2/notes/page") return json({ items: created ? [fresh, deleted] : [deleted], has_more: false });
    if (path === "/v2/notes" && init?.method === "POST") {
      expect(JSON.parse(String(init.body))).toMatchObject({ body: "", source_kind: "manual" });
      created = true;
      return json({ note: fresh }, 201);
    }
    if (path === "/v2/notes/independent" && init?.method === "PATCH") {
      const changes = JSON.parse(String(init.body));
      expect(changes.expected_version).toBe(fresh.version);
      Object.assign(fresh, changes, { version: fresh.version + 1 });
      return json({ note: fresh });
    }
    throw new Error(path);
  });
  vi.stubGlobal("fetch", fetcher);
  const api = new HttpMeetingApi("http://localhost");
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />);
  expect(await screen.findByRole("button", { name: /历史记录.*原会议已删除/ })).toBeVisible();
  expect(screen.queryByText("下一页笔记")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "新建笔记" }));
  expect(await screen.findByRole("button", { name: /未命名笔记.*独立笔记/ })).toBeVisible();
  expect(screen.getByText("独立笔记")).toBeVisible();
  const title = screen.getByRole("textbox", { name: "笔记标题" });
  fireEvent.change(title, { target: { value: "单独记录" } });
  await waitFor(() => expect(fresh.title).toBe("单独记录"), { timeout: 1600 });
  fireEvent.change(screen.getByRole("textbox", { name: "笔记正文" }), { target: { value: "下一次发布" } });
  await waitFor(() => expect(fresh.body).toBe("下一次发布"), { timeout: 1600 });
  expect(fresh.version).toBe(3);
});

it("flushes edits before creating another note and preserves the draft on error", async () => {
  const createNote = vi.fn(async () => ({ ...note(), noteId: "next", title: "新建", standalone: true, meetingId: null }));
  const api = { listMeetings: vi.fn().mockResolvedValue({ meetings: [] }),
    listNotes: vi.fn().mockResolvedValue([note()]), createNote,
    updateNote: vi.fn().mockRejectedValue(new Error("暂时无法保存")),
  } as unknown as MeetingApi;
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />);
  const field = await screen.findByRole("textbox", { name: "笔记正文" });
  fireEvent.change(field, { target: { value: "保留本地草稿" } });
  fireEvent.click(screen.getByRole("button", { name: "新建笔记" }));
  expect(await screen.findByText("暂时无法保存")).toBeVisible();
  expect(createNote).not.toHaveBeenCalled();
  expect(field).toHaveValue("保留本地草稿");
});

it("flushes a standalone draft before project import, using the new version and automatic activation", async () => {
  const initial = { ...note(), standalone: true, meetingId: null, sourceKind: "manual", evidence: [] };
  let resolve!: (value: unknown) => void;
  const api = {
    listMeetings: vi.fn().mockResolvedValue({ meetings: [] }),
    listNotes: vi.fn().mockResolvedValue([initial]),
    updateNote: vi.fn(() => new Promise(done => { resolve = done; })),
  } as unknown as MeetingApi;
  const page = { items: [], hasMore: false, nextCursor: null };
  const knowledgeApi = {
    listProjects: vi.fn().mockResolvedValue({ ...page, items: [{ id: "p", name: "发布项目", archivedAtMs: null }] }),
    listDocuments: vi.fn().mockResolvedValue(page),
    listFolders: vi.fn().mockResolvedValue(page),
    importNote: vi.fn().mockResolvedValue({
      document: { id: "d", projectId: "p", status: "active", activeVersionId: "v2" },
      version: { id: "v2" }, alreadyImported: false,
    }),
  } as unknown as KnowledgeApi;
  render(<NotesCenter api={api} knowledgeApi={knowledgeApi}
    onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />);
  const field = await screen.findByRole("textbox", { name: "笔记正文" });
  fireEvent.change(field, { target: { value: "新的发布时间" } });
  fireEvent.click(screen.getByRole("button", { name: "加入项目资料" }));
  expect(api.updateNote).toHaveBeenCalledWith("note-1", 1, { title: initial.title, body: "新的发布时间" });
  expect(knowledgeApi.listProjects).not.toHaveBeenCalled();
  await act(async () => resolve({ ...initial, version: 2, body: "新的发布时间" }));
  const dialog = within(await screen.findByRole("dialog", { name: "加入项目资料库" }));
  await dialog.findByRole("option", { name: "发布项目" });
  fireEvent.change(dialog.getByLabelText("入库项目"), { target: { value: "p" } });
  const submit = dialog.getByRole("button", { name: "加入项目资料" });
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
  expect(knowledgeApi.importNote).toHaveBeenCalledWith("note-1", {
    projectId: "p", expectedSourceVersion: 2, folderId: null, autoConfirm: true,
  });
  expect(await dialog.findByText(/已加入项目资料，可用于后续会议/)).toBeVisible();
});

it.each(["archive", "search"])("locks previous editor until the %s request selects the new note", async (mode) => {
  let finish!: (value: MeetingNote[]) => void;
  const second = { ...note(), noteId: "new-note", title: "目标笔记", body: "目标正文",
    status: mode === "archive" ? "archived" as const : "active" as const };
  const listNotes = vi.fn().mockResolvedValueOnce([note()])
    .mockImplementationOnce(() => new Promise<MeetingNote[]>(done => { finish = done; }));
  const api = { listNotes, listMeetings: vi.fn().mockResolvedValue({ meetings: [] }),
    updateNote: vi.fn() } as unknown as MeetingApi;
  render(<NotesCenter api={api} onOpenMeetings={vi.fn()} onOpenMeeting={vi.fn()} onOpenEvidence={vi.fn()} />);
  const body = await screen.findByRole("textbox", { name: "笔记正文" });
  const title = screen.getByRole("textbox", { name: "笔记标题" });
  await waitFor(() => expect(body).toHaveValue(note().body));
  if (mode === "archive") fireEvent.click(screen.getByRole("button", { name: "已归档" }));
  else fireEvent.change(screen.getByRole("textbox", { name: "搜索笔记" }), { target: { value: "目标" } });
  expect(body).toHaveAttribute("readonly");
  expect(title).toHaveAttribute("readonly");
  expect(screen.getByRole("button", { name: "归档笔记" })).toBeDisabled();
  await waitFor(() => expect(listNotes).toHaveBeenCalledTimes(2));
  fireEvent.change(body, { target: { value: "不应写入旧笔记" } });
  await act(async () => finish([second]));
  await waitFor(() => expect(body).toHaveValue(second.body));
  expect(title).toHaveValue(second.title);
  expect(body).not.toHaveAttribute("readonly");
  expect(title).not.toHaveAttribute("readonly");
  expect(api.updateNote).not.toHaveBeenCalled();
});
