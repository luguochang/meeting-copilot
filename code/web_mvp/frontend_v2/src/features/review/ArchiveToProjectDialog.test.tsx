import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import type { KnowledgeApi } from "../../api/knowledge";
import { archiveMeetingToProject, type ArchiveResult } from "../../api/knowledgeClosure";
import type { ReviewDocument } from "../../domain/events";
import { ArchiveToProjectDialog } from "./ArchiveToProjectDialog";
import { ReviewArchiveArea, ReviewArchiveButton } from "./ReviewArchiveArea";

vi.mock("../../api/knowledgeClosure", () => ({ archiveMeetingToProject: vi.fn() }));

const archive = vi.mocked(archiveMeetingToProject);
const minutes: ReviewDocument = {
  meetingId: "meeting", documentId: "minutes-id", kind: "minutes", userVersion: 0, revision: 1,
  sourceRevision: 1, source: "ai_generated", contentJson: { markdown: "初稿" },
  aiVersion: 1, dirtyState: "saved", updatedAtMs: 2,
};
const actions: ReviewDocument = {
  ...minutes, documentId: "actions-id", kind: "action_items", source: "user_final", userVersion: 3,
};
const receipt: ArchiveResult = {
  meeting_id: "meeting", project_id: "project2", user_version: 1, version_id: "v1",
  document_id: "doc", confirmed: true, already_archived: false, reconcile_job_id: null,
  summary: {
    summary_text: "周五提交报告", key_terms: ["报告"], summary_source: "extractive",
    project_id: "project2", document_id: "doc", version_id: "v1", updated_at_ms: 1, content_hash: "hash",
  },
};
function fixture(bound: string | null = "project2") {
  const knowledgeApi = {
    getMeetingContext: vi.fn().mockResolvedValue({ projectId: bound }),
    listProjects: vi.fn().mockImplementation(async (cursor) => cursor ? {
      items: [{ id: "project2", name: "产品二期", archivedAtMs: null }], nextCursor: null, hasMore: false,
    } : {
      items: [
        { id: "project1", name: "产品一期", archivedAtMs: null },
        { id: "old", name: "已归档项目", archivedAtMs: 100 },
      ],
      nextCursor: "next", hasMore: true,
    }),
  } as unknown as KnowledgeApi;
  return {
    meetingId: "meeting", knowledgeApi, documents: { minutes, action_items: actions }, saveStates: {},
    onClose: vi.fn(), onArchived: vi.fn(), onOpenProject: vi.fn(),
  };
}

beforeEach(() => { archive.mockReset().mockResolvedValue(receipt); });

it("does not archive on mount, selection, candidate opt-in or closing without confirmation", async () => {
  const props = fixture(null);
  const user = userEvent.setup();
  render(<ArchiveToProjectDialog {...props} />);
  const project = await screen.findByRole("combobox", { name: "目标项目" });
  expect(project).toHaveValue("");
  expect(screen.queryByText("已归档项目")).not.toBeInTheDocument();
  const confirm = screen.getByRole("button", { name: "确认归档" });
  expect(confirm).toBeDisabled();
  await user.selectOptions(project, "project1");
  const kind = screen.getByRole("combobox", { name: "归档文稿" });
  expect(within(kind).getAllByRole("option").map((node) => node.textContent))
    .toEqual(["会议纪要", "决策", "待办", "风险", "会议文字"]);
  await user.selectOptions(kind, "risks");
  expect(confirm).toBeDisabled();
  await user.selectOptions(kind, "action_items");
  expect(confirm).toBeEnabled();
  await user.click(screen.getByRole("checkbox"));
  await user.click(screen.getByRole("button", { name: "取消" }));
  expect(props.onClose).toHaveBeenCalledOnce();
  expect(archive).not.toHaveBeenCalled();
});

it("requires explicit acceptance of an AI draft, defaults to no reconciliation and links to the project", async () => {
  const props = fixture();
  const user = userEvent.setup();
  render(<ArchiveToProjectDialog {...props} />);
  expect(await screen.findByRole("combobox", { name: "目标项目" })).toHaveValue("project2");
  expect(screen.getByRole("combobox", { name: "归档文稿" })).toHaveValue("minutes");
  expect(screen.getByText(/点击确认后，将采纳当前文稿为人工确认终稿并加入项目可用资料/)).toBeVisible();
  expect(screen.getByRole("checkbox")).not.toBeChecked();
  expect(archive).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "确认归档" }));
  expect(archive).toHaveBeenCalledExactlyOnceWith("meeting", {
    project_id: "project2", document_kind: "minutes", accept_ai_draft_as_final: true,
    confirm_available: true, trigger_summary: true, trigger_reconcile: false,
  });
  expect(await screen.findByText("归档成功")).toBeVisible();
  expect(screen.getByText("周五提交报告")).toBeVisible();
  expect(props.onArchived).toHaveBeenCalledWith("minutes", receipt);
  await user.click(screen.getByRole("button", { name: "查看该项目" }));
  expect(props.onOpenProject).toHaveBeenCalledWith("project2");
  expect(props.onClose).toHaveBeenCalledOnce();
});

it("refreshes the expanded advanced panel after manual archive, syncing the final kind and optional extraction", async () => {
  const props = fixture("project1");
  const refresh = vi.fn();
  const user = userEvent.setup();
  archive.mockImplementation(async () => {
    vi.mocked(props.knowledgeApi.getMeetingContext).mockResolvedValue({
      meetingId: "meeting", projectId: "project2", folderId: null, documentIds: null, revision: 1, selectionMode: "project",
    });
    return { ...receipt, user_version: 3, reconcile_job_id: "job" };
  });
  function Host() {
    const [open, setOpen] = useState(false);
    return <>
      <ReviewArchiveButton onOpen={() => setOpen(true)} />
      <ReviewArchiveArea {...props} open={open} onClose={() => setOpen(false)} onRefresh={refresh} />
    </>;
  }
  render(<Host />);
  expect(screen.queryByText("项目归档与资料复用")).toBeNull();
  const advanced = () => screen.getByRole("combobox", { name: "使用哪份人工终稿" });
  expect(screen.queryByRole("combobox", { name: "使用哪份人工终稿" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "归档到项目" }));
  await user.selectOptions(await screen.findByRole("combobox", { name: "目标项目" }), "project2");
  expect(screen.getByText(/将改绑到所选项目/)).toBeVisible();
  await user.selectOptions(screen.getByRole("combobox", { name: "归档文稿" }), "action_items");
  await user.click(screen.getByRole("checkbox"));
  expect(archive).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "确认归档" }));
  expect(archive).toHaveBeenCalledExactlyOnceWith("meeting", expect.objectContaining({
    project_id: "project2", document_kind: "action_items", accept_ai_draft_as_final: false, trigger_reconcile: true,
  }));
  expect(await screen.findByText(/项目核对任务已创建/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "更多资料操作" }));
  expect(refresh).toHaveBeenCalledOnce();
  expect(advanced()).toHaveValue("action_items");
  expect(await screen.findByText(/使用已保存的第 3 版/)).toBeVisible();
  expect(props.knowledgeApi.getMeetingContext).toHaveBeenCalledTimes(2);
});

it("shows a duplicate receipt without implying a superseded version is usable, even if refresh fails", async () => {
  const props = fixture();
  props.onArchived.mockRejectedValue(new Error("offline"));
  archive.mockResolvedValue({ ...receipt, already_archived: true, confirmed: false });
  render(<ArchiveToProjectDialog {...props} />);
  await screen.findByRole("checkbox");
  fireEvent.click(screen.getByRole("button", { name: "确认归档" }));
  expect(await screen.findByText("当前版本已归档至该项目，无需重复入库")).toBeVisible();
  expect(screen.getByText(/当前未启用/)).toBeVisible();
  expect(await screen.findByRole("alert")).toHaveTextContent("已收到归档回执");
  expect(screen.queryByRole("button", { name: "确认归档" })).not.toBeInTheDocument();
  expect(archive).toHaveBeenCalledOnce();
});

it("blocks unsaved edits and repeated submission in flight and allows explicit retry after failure", async () => {
  const props = fixture();
  const view = render(<ArchiveToProjectDialog {...props} saveStates={{ minutes: "unsaved" }} />);
  expect(await screen.findByText(/还有修改未保存/)).toBeVisible();
  const confirm = screen.getByRole("button", { name: "确认归档" });
  expect(confirm).toBeDisabled();
  view.rerender(<ArchiveToProjectDialog {...props} />);
  archive.mockRejectedValueOnce(new Error("请核对当前版本"));
  fireEvent.click(confirm);
  expect(confirm).toBeDisabled();
  fireEvent.click(confirm);
  expect(await screen.findByRole("alert")).toHaveTextContent("请核对当前版本");
  expect(archive).toHaveBeenCalledOnce();
  expect(props.onArchived).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  expect(await screen.findByText("归档成功")).toBeVisible();
  expect(archive).toHaveBeenCalledTimes(2);
});
