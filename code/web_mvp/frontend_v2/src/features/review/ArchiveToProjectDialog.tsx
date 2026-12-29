import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { CheckCircle2, FolderPlus, LoaderCircle, X } from "lucide-react";
import type { KnowledgeApi, KnowledgeProject } from "../../api/knowledge";
import { archiveMeetingToProject, type ArchiveResult } from "../../api/knowledgeClosure";
import { useModalDialog } from "../../components/useModalDialog";
import type { ReviewDocumentKind, ReviewDocuments } from "../../domain/events";
import type { DocumentSaveState } from "./useReviewDocumentDraft";

interface Props {
  knowledgeApi: KnowledgeApi;
  meetingId: string;
  documents: ReviewDocuments;
  saveStates: Partial<Record<ReviewDocumentKind, DocumentSaveState>>;
  onArchived(kind: ReviewDocumentKind, result: ArchiveResult): void | Promise<void>;
  onOpenProject?(id: string): void;
  onMore?(): void;
  onClose(): void;
}

const kinds: Record<ReviewDocumentKind, string> = {
  minutes: "会议纪要", decisions: "决策", action_items: "待办", risks: "风险", transcript: "会议文字",
};

async function activeProjects(api: KnowledgeApi, signal: AbortSignal) {
  const projects = new Map<string, KnowledgeProject>();
  const seen = new Set<string>();
  let cursor: string | null = null;
  do {
    const page = await api.listProjects(cursor, signal);
    for (const item of page.items) if (item.archivedAtMs == null) projects.set(item.id, item);
    cursor = page.hasMore ? page.nextCursor : null;
    if (cursor && seen.has(cursor)) throw new Error("项目列表读取不完整，请重试。");
    if (cursor) seen.add(cursor);
  } while (cursor && !signal.aborted);
  return [...projects.values()];
}

function useProjectChoices(api: KnowledgeApi, meetingId: string) {
  const [projects, setProjects] = useState<KnowledgeProject[]>([]);
  const [bound, setBound] = useState<string | null>(null);
  const [projectId, setProjectId] = useState("");
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    setLoading(true);
    setFailed(false);
    void Promise.all([api.getMeetingContext(meetingId, signal), activeProjects(api, signal)])
      .then(([context, items]) => {
        if (signal.aborted) return;
        setBound(context.projectId);
        setProjects(items);
        setProjectId(items.find((item) => item.id === context.projectId)?.id ?? "");
      })
      .catch(() => { if (!signal.aborted) setFailed(true); })
      .finally(() => { if (!signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [api, meetingId, retry]);
  return { projects, bound, projectId, setProjectId, loading, failed, reload: () => setRetry((n) => n + 1) };
}

function ArchiveReceipt({ result, name }: { result: ArchiveResult; name: string }) {
  const title = result.already_archived ? "当前版本已归档至该项目，无需重复入库" : "归档成功";
  return (
    <div className="archive-receipt" role="status">
      <strong>{title}</strong>
      <p>{result.confirmed
        ? `「${name}」已可引用第 ${result.user_version} 版人工终稿。`
        : "该归档版本当前未启用。请在资料库核对最新版本，已有修订已保留。"}</p>
      <section className="archive-receipt-summary">
        <h3>资料摘要</h3>
        <p>{result.summary.summary_text}</p>
      </section>
      {result.reconcile_job_id && <p>项目核对任务已创建。候选需经你确认后才会更新项目。</p>}
    </div>
  );
}

export function ArchiveToProjectDialog({
  knowledgeApi, meetingId, documents, saveStates, onArchived, onOpenProject, onClose, onMore,
}: Props) {
  const choices = useProjectChoices(knowledgeApi, meetingId);
  const { projects, projectId, loading, failed, bound } = choices;
  const [kind, setKind] = useState<ReviewDocumentKind>("minutes");
  const [reconcile, setReconcile] = useState(false);
  const [result, setResult] = useState<ArchiveResult | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  const dialog = useModalDialog(true, onClose, busy);
  const selected = projects.find((item) => item.id === projectId);
  const draft = documents[kind];
  const aiDraft = draft?.source === "ai_generated";
  const pendingEdits = Object.values(saveStates).some((state) => state && state !== "saved");
  const blocked = pendingEdits ? "还有修改未保存。请先保存文稿，再确认归档。"
    : !draft?.documentId || draft.source === "unknown" ? `暂无可归档的${kinds[kind]}，请先生成或保存文稿。`
    : draft.dirtyState !== "saved" ? "文稿依据已变化。请核对并保存后再归档。" : "";

  async function confirm() {
    if (loading || failed || !selected || blocked || submitting.current || result) return;
    submitting.current = true;
    setError("");
    setBusy(true);
    try {
      const receipt = await archiveMeetingToProject(meetingId, {
        project_id: projectId, document_kind: kind,
        accept_ai_draft_as_final: aiDraft, confirm_available: true,
        trigger_summary: true, trigger_reconcile: reconcile,
      });
      setResult(receipt);
      void Promise.resolve().then(() => onArchived(kind, receipt)).catch(() => {
        setError("已收到归档回执，但本页未能刷新。请重新打开会议查看最新状态。");
      });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "归档未完成，请检查项目和文稿后重试。");
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  const openProject = onOpenProject && result ? () => {
    onClose();
    onOpenProject(result.project_id);
  } : null;
  return createPortal(
    <div className="archive-overlay">
      <section className="archive-dialog" ref={dialog} role="dialog" aria-modal="true"
        aria-label="归档到项目" tabIndex={-1}>
        <header>
          {result ? <CheckCircle2 size={20} aria-hidden /> : <FolderPlus size={20} aria-hidden />}
          <h2>归档到项目</h2>
          <button className="icon-button" type="button" aria-label="关闭归档窗口" disabled={busy} onClick={onClose}>
            <X size={17} />
          </button>
        </header>
        <div className="archive-dialog-body">
          {result ? <ArchiveReceipt result={result} name={selected?.name ?? "目标项目"} />
            : loading ? <p role="status">正在读取可用项目…</p>
            : failed ? <div role="alert">暂时无法读取项目。
                <button type="button" className="secondary-button" onClick={choices.reload}>重新加载</button>
              </div>
            : projects.length === 0 ? <p>还没有可用项目。请先到「资料库」新建项目，或恢复已归档的项目。</p>
            : <>
              <div className="archive-fields">
                <label>目标项目
                  <select data-dialog-initial-focus disabled={busy} value={projectId}
                    onChange={(event) => { choices.setProjectId(event.target.value); setError(""); }}>
                    <option value="">请选择项目</option>
                    {projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
                  </select>
                </label>
                <label>归档文稿
                  <select value={kind} disabled={busy}
                    onChange={(event) => { setKind(event.target.value as ReviewDocumentKind); setError(""); }}>
                    {Object.entries(kinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                </label>
              </div>
              {bound && projectId && bound !== projectId && (
                <p className="archive-warning">确认后，本场会议将改绑到所选项目。原项目的归档资料可能需要复核。</p>
              )}
              {blocked ? <p className="archive-warning" role="status">{blocked}</p> : (
                <p className="archive-notice">{aiDraft
                  ? "当前为 AI 初稿。点击确认后，将采纳当前文稿为人工确认终稿并加入项目可用资料，供后续会议直接引用。"
                  : `将第 ${draft?.userVersion} 版已保存的人工终稿加入项目可用资料，供后续会议直接引用。`}</p>
              )}
              <label className="archive-option">
                <input type="checkbox" checked={reconcile} disabled={busy || !!blocked}
                  onChange={(event) => setReconcile(event.target.checked)} />
                同时用 AI 提取项目决策与待办候选
              </label>
              <small>已配置 AI 时，服务商可接收文稿进行摘要精炼。项目候选需另行确认。</small>
            </>}
          {error && <p className="archive-warning" role="alert">{error}</p>}
        </div>
        <footer>
          {onMore && <button type="button" className="archive-more" disabled={busy} onClick={onMore}>
            更多资料操作
          </button>}
          <button type="button" className="secondary-button" disabled={busy} onClick={onClose}>{result ? "完成" : "取消"}</button>
          {openProject ? <button type="button" className="primary-button" onClick={openProject}>查看该项目</button>
            : !result && <button type="button" className="primary-button" onClick={() => void confirm()}
                disabled={!selected || loading || failed || busy || !!blocked}>
                {busy && <LoaderCircle className="spin" size={16} />}{busy ? "归档中…" : "确认归档"}
              </button>}
        </footer>
      </section>
    </div>,
    document.body,
  );
}
