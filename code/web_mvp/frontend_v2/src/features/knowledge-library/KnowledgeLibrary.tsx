import { type Confirmation, type FormKind, descendants, folderOptions, initialForm, usePageProtection } from "./useLibraryForms";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, FileText, Folder, FolderPlus, Library, LoaderCircle, Plus, RefreshCw, Upload } from "lucide-react";
import type { KnowledgeApi, KnowledgeDetail, KnowledgeDocument, KnowledgeFolder, KnowledgeJob, KnowledgeLocator, KnowledgeProject, KnowledgeSource, KnowledgeVersion, KnowledgeVersionMetadata } from "../../api/knowledge";
import { DocumentSummary } from "./DocumentSummary";
import { ProjectMeetingsPanel } from "./ProjectMeetingsPanel";
import { ProjectNavigation, type LibraryView } from "./ProjectNavigation";
import { DraftConflictDialog } from "./DraftConflictDialog";
import { ProductNavigation, type ActiveMeetingNavigation } from "../../components/ProductNavigation";
import "./knowledgeLibrary.css";
import type { ProjectOutcomesApi, ProjectSourceRef } from "../../api/projectOutcomes";
import { ProjectWorkspace } from "../project-workspace/ProjectWorkspace";
import type { MemoryApi } from "../../api/memory";
import type { MemoryReconcileApi } from "../../api/memoryReconcile";
import "./libraryFlow.css";
import type { ProjectReconcileApi } from "../../api/projectReconcile";

interface DocumentSnapshot {
  detail: KnowledgeDetail;
  version: KnowledgeVersion;
}

async function readCurrentVersion(api: KnowledgeApi, detail: KnowledgeDetail, signal?: AbortSignal, linkedId?: string) {
  const id = linkedId ?? detail.latestDraftVersionId;
  return id && id !== detail.version?.id ? api.getVersion(detail.document.id, id, signal) : detail.version;
}

interface Props {
  onStartMeeting?: (projectId: string) => void;
  reconcileApi?: ProjectReconcileApi; initialProjectTab?: "state" | "proposals" | "wiki" | "jobs";
  initialDocumentId?: string | null;
  memoryApi?: MemoryApi;
  memoryReconcileApi?: MemoryReconcileApi;
  projectApi?: ProjectOutcomesApi;
  api: KnowledgeApi; onOpenMeetings: () => void; onOpenNotes: () => void; onOpenCapabilities: () => void;
  onOpenMeeting: (id: string) => void; activeMeeting?: ActiveMeetingNavigation | null; onOpenActiveMeeting?: () => void;
  initialSourceId?: string | null; initialProjectId?: string | null; initialMeetingId?: string | null; initialContextRevision?: number | null; initialVersionId?: string | null; initialContentHash?: string | null;
}
function message(error: unknown): string { return error instanceof Error ? error.message : "操作未完成，请重试。"; }
function statusLabel(document: KnowledgeDocument): string {
  if (document.status === "deleted") return "已删除";
  if (document.status === "disabled") return "已停用";
  if (document.sourceStatus === "needs_review") return "来源有更新";
  if (document.sourceStatus === "deleted") return "来源已删除";
  if (document.importStatus === "pending") return "正在转换";
  if (document.importStatus === "needs_ocr") return "扫描件需要文字识别";
  if (document.importStatus === "unavailable") return "转换能力暂不可用";
  if (document.importStatus === "failed") return "转换失败";
  return document.status === "active" ? "已生效" : "待核对";
}
function sourceLocation(locator: KnowledgeLocator): string {
  const page = locator.page ?? locator.page_number;
  const paragraph = locator.paragraph ?? locator.paragraph_number;
  if (typeof page === "number") return `第 ${page} 页`;
  if (typeof paragraph === "number") return `第 ${paragraph} 段`;
  return "转换文本";
}
function progressLabel(progress: string): string {
  return ({ waiting: "等待转换", waiting_recovery: "等待恢复处理", extracting: "正在提取文字", cleaning: "正在清理原文件", cancelled: "已取消", extracted: "文字已提取", completed: "已完成", failed: "处理未完成", needs_ocr: "需要文字识别", unavailable: "转换能力暂不可用" } as Record<string, string>)[progress] ?? "处理中";
}
function inactiveJob(job: KnowledgeJob): boolean { return ["succeeded", "failed", "cancelled"].includes(job.status); }
function useLibraryState(props: Props) {
  const { initialProjectTab, initialProjectId, initialDocumentId } = props;
  const [libraryView, setLibraryView] = useState<LibraryView>(initialProjectTab ? "project" : "documents");
  const [showProjectTools, setShowProjectTools] = useState(false);
  const [projectEditing, setProjectEditing] = useState(false);
  const [projects, setProjects] = useState<KnowledgeProject[]>([]); const [projectReload, setProjectReload] = useState(0); const [projectCursor, setProjectCursor] = useState<string | null>(null);
  const [projectId, setProjectId] = useState<string | null>(initialProjectId ?? null); const [showArchived, setShowArchived] = useState(false);
  const [folders, setFolders] = useState<KnowledgeFolder[]>([]); const [folderId, setFolderId] = useState<string | null>(null);
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([]); const [cursor, setCursor] = useState<string | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null); const [previousCursors, setPreviousCursors] = useState<(string | null)[]>([]);
  const [query, setQuery] = useState(""); const [search, setSearch] = useState(""); const [refresh, setRefresh] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(initialDocumentId ?? null); const [detail, setDetail] = useState<KnowledgeDetail | null>(null);
  const [version, setVersion] = useState<KnowledgeVersion | null>(null); const [versions, setVersions] = useState<KnowledgeVersionMetadata[]>([]); const [moreVersions, setMoreVersions] = useState(false);
  const [content, setContent] = useState(""); const [dirty, setDirty] = useState(false); const [job, setJob] = useState<KnowledgeJob | null>(null);
  const [loading, setLoading] = useState(true); const [detailLoading, setDetailLoading] = useState(false); const [detailReload, setDetailReload] = useState(0); const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null); const [notice, setNotice] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [form, setForm] = useState<FormKind | null>(null); const [name, setName] = useState(""); const [description, setDescription] = useState("");
  const [targetFolder, setTargetFolder] = useState(""); const [file, setFile] = useState<File | null>(null); const [text, setText] = useState("");
  const [manualKind, setManualKind] = useState<"note" | "meeting_document">("note"); const [sourceMeetingId, setSourceMeetingId] = useState("");
  const [conflict, setConflict] = useState<DocumentSnapshot | null>(null);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [source, setSource] = useState<KnowledgeSource | null>(null);
  const pendingSourceRef = useRef<KnowledgeSource | null>(null);
  const selectedRef = useRef(selectedId); selectedRef.current = selectedId; const dirtyRef = useRef(dirty); dirtyRef.current = dirty;
  const project = projects.find((x) => x.id === projectId); const folder = folders.find((x) => x.id === folderId); const orderedFolders = useMemo(() => folderOptions(folders), [folders]);
  const editFolderExcluded = form === "folder-edit" && folderId ? descendants(folders, folderId) : new Set<string>();
  const previewSourceStale = (version?.sourceStatus ?? detail?.document.sourceStatus ?? "current") !== "current";
  const initial = initialForm(form, project, folder, detail);
  const formDirty = !!form && !!(file || text || sourceMeetingId || name !== initial.name ||
    description !== initial.description || (form !== "project" && form !== "project-edit" && targetFolder !== initial.parent));
  const guard = (action: () => void) => {
    if (projectEditing) { setNotice("请先保存或取消项目事项编辑，再切换页面。"); return; }
    if (busy) { setNotice("当前操作完成后再切换。"); return; }
    if (dirty || formDirty) setConfirmation({ text: "还有未保存的资料修改。离开会丢弃这些修改。",
      action: () => { setForm(null); setDirty(false); setContent(version?.content ?? ""); action(); } });
    else action();
  };
  const openProjectDocument = (value: ProjectSourceRef) => guard(() => {
    if (value.sourceType !== "document" || !value.documentId || !value.versionId || value.ordinal === undefined) return;
    pendingSourceRef.current = { sourceType: "document", sourceId: value.sourceId, documentId: value.documentId, projectId: value.projectId, title: value.title ?? "项目资料", versionId: value.versionId, version: value.version, contentHash: value.contentHash, ordinal: value.ordinal, quote: value.quote, locator: { ...value.locator, type: typeof value.locator.type === "string" ? value.locator.type : "converted_text" } };
    setLibraryView("documents"); setProjectId(value.projectId); setSelectedId(value.documentId); setDetailReload((x) => x + 1);
  });
  const resetPage = () => { setCursor(null); setPreviousCursors([]); };
  const refreshList = () => setRefresh((x) => x + 1);
  const installDetail = useCallback((value: KnowledgeDetail, currentVersion: KnowledgeVersion | null) => { setDetail(value); setVersion(currentVersion); setContent(currentVersion?.content ?? ""); setDirty(false); setSource(null); }, []);
  const startMeeting = project?.archivedAtMs === null && props.onStartMeeting
    ? () => guard(() => props.onStartMeeting?.(project.id)) : undefined;
  return { ...props, formDirty, libraryView, setLibraryView, showProjectTools, setShowProjectTools, projectEditing, setProjectEditing,
    projects, setProjects, projectReload, setProjectReload, projectCursor, setProjectCursor, projectId, setProjectId,
    showArchived, setShowArchived, folders, setFolders, folderId, setFolderId, documents, setDocuments, cursor, setCursor,
    nextCursor, setNextCursor, previousCursors, setPreviousCursors, query, setQuery, search, setSearch, refresh, setRefresh,
    selectedId, setSelectedId, detail, setDetail, version, setVersion, versions, setVersions, moreVersions, setMoreVersions,
    content, setContent, dirty, setDirty, job, setJob, loading, setLoading, detailLoading, setDetailLoading, detailReload,
    setDetailReload, busy, setBusy, error, setError, notice, setNotice, exporting, setExporting, form, setForm, name,
    setName, description, setDescription, targetFolder, setTargetFolder, file, setFile, text, setText, manualKind, setManualKind,
    sourceMeetingId, setSourceMeetingId, conflict, setConflict, confirmation, setConfirmation, source, setSource, pendingSourceRef,
    selectedRef, dirtyRef, project, folder, orderedFolders, editFolderExcluded, previewSourceStale, guard, openProjectDocument,
    resetPage, refreshList, installDetail, startMeeting };
}
type State = ReturnType<typeof useLibraryState>;

function useCatalog(state: State) {
  const { api, initialProjectId, projectReload, setProjects, setProjectCursor, setShowArchived, setProjectId,
    setLoading, setError, setSearch, query, projectId, setFolders, refresh, folderId, setDocuments, cursor, search, setNextCursor } = state;
  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      const items: KnowledgeProject[] = [];
      const seen = new Set<string>();
      let cursor: string | null = null;
      do {
        const page = await api.listProjects(cursor, controller.signal);
        if (controller.signal.aborted) return;
        items.push(...page.items);
        cursor = page.hasMore ? page.nextCursor : null;
        if (cursor && seen.has(cursor)) throw new Error("项目分页未能继续，请刷新资料库。");
        if (cursor) seen.add(cursor);
      } while (cursor && initialProjectId && !items.some((item) => item.id === initialProjectId));
      setProjects(items);
      setProjectCursor(cursor);
      if (items.some((item) => item.id === initialProjectId && item.archivedAtMs !== null)) setShowArchived(true);
      setProjectId((id) => id ?? items.find((item) => item.archivedAtMs === null)?.id ?? null);
    })().catch((e) => { if (!controller.signal.aborted) setError(message(e)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [api, initialProjectId, projectReload, setProjectCursor, setProjects, setShowArchived, setProjectId, setLoading, setError]);
  useEffect(() => { const timer = window.setTimeout(() => setSearch(query.trim()), 200); return () => window.clearTimeout(timer); }, [query, setSearch]);
  useEffect(() => {
    if (!projectId) { setFolders([]); return; }
    const controller = new AbortController();
    void (async () => { const all: KnowledgeFolder[] = []; let next: string | null = null; const cursors = new Set<string>(); do { const page = await api.listFolders(projectId, next, controller.signal); all.push(...page.items); next = page.hasMore ? page.nextCursor : null; if (next && cursors.has(next)) throw new Error("目录分页未能继续，请刷新资料库。"); if (next) cursors.add(next); } while (next && !controller.signal.aborted); if (!controller.signal.aborted) setFolders(all); })().catch((e) => { if (!controller.signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, [api, projectId, refresh, setFolders, setError]);
  useEffect(() => {
    if (!projectId) { setDocuments([]); return; }
    const controller = new AbortController(); setLoading(true);
    void api.listDocuments({ projectId, folderId, query: search, cursor, limit: 25 }, controller.signal).then((page) => { if (controller.signal.aborted) return; setDocuments(page.items); setNextCursor(page.hasMore ? page.nextCursor : null); }).catch((e) => { if (!controller.signal.aborted) setError(message(e)); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [api, cursor, folderId, projectId, refresh, search, setDocuments, setNextCursor, setLoading, setError]);
}

function useSelectedDocument(state: State) {
  const { api, selectedId, setDetail, setVersion, setContent, setVersions, setJob, setDetailLoading, setError, setSource,
    setMoreVersions, setDocuments, pendingSourceRef, dirtyRef, installDetail, detailReload, job, selectedRef, setRefresh, setDetailReload,
    setNotice } = state;
  useEffect(() => {
    if (!selectedId) { setDetail(null); setVersion(null); setContent(""); setVersions([]); setJob(null); return; }
    const controller = new AbortController(); setDetailLoading(true); setError(null); setJob(null); setDetail(null); setVersion(null); setVersions([]); setMoreVersions(false); setSource(null);
    void (async () => {
      const value = await api.getDocument(selectedId, controller.signal);
      const linkedSource = pendingSourceRef.current?.documentId === selectedId ? pendingSourceRef.current : null;
      const currentVersion = await readCurrentVersion(api, value, controller.signal, linkedSource?.versionId);
      if (controller.signal.aborted || dirtyRef.current) return;
      installDetail(value, currentVersion);
      if (value.document.importStatus !== "pending") {
        setNotice((n) => n === "正在提取文字…" ? null : n);
        setDocuments((docs) => docs.map((item) => item.id === selectedId && item.importStatus === "pending" ? value.document : item));
      }
      if (linkedSource) { setSource(linkedSource); pendingSourceRef.current = null; }
      const history = await api.listVersions(selectedId); if (controller.signal.aborted) return; setVersions(history.items); setMoreVersions(history.hasMore);
      if (value.document.importStatus === "pending" || ["failed", "unavailable", "needs_ocr"].includes(value.document.importStatus)) {
        const jobs = await api.listJobs(value.document.projectId, selectedId, controller.signal); if (!controller.signal.aborted) setJob(jobs.items.find((x) => x.documentId === selectedId && x.type === "import") ?? null);
      }
    })().catch((e) => { if (!controller.signal.aborted) setError(message(e)); }).finally(() => { if (!controller.signal.aborted) setDetailLoading(false); });
    return () => controller.abort();
  }, [api, detailReload, installDetail, selectedId, pendingSourceRef, dirtyRef, setDetail, setVersion, setContent,
    setVersions, setJob, setDetailLoading, setError, setSource, setMoreVersions, setNotice, setDocuments]);
  useEffect(() => {
    if (!job || inactiveJob(job)) return;
    const controller = new AbortController();
    let running = false;
    const timer = window.setInterval(() => {
      if (running) return;
      running = true;
      void api.getJob(job.id, controller.signal).then((next) => {
        if (controller.signal.aborted || selectedRef.current !== next.documentId) return;
        setJob(next);
        if (!inactiveJob(next)) return;
        setNotice(null);
        setRefresh((n) => n + 1);
        if (!dirtyRef.current) setDetailReload((n) => n + 1);
      }).catch((e) => { if (!controller.signal.aborted) setError(message(e)); }).finally(() => { running = false; });
    }, 1200);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [api, job, selectedRef, dirtyRef, setError, setJob, setNotice, setRefresh, setDetailReload]);
}

function useLinkedSource(state: State) {
  const { initialSourceId, initialProjectId, initialMeetingId, initialContextRevision, initialVersionId, initialContentHash,
    api, pendingSourceRef, dirtyRef, setProjectId, setSelectedId, setError } = state;
  useEffect(() => {
    if (!initialSourceId || !initialProjectId) return;
    const controller = new AbortController();
    void (async () => {
      const value = initialMeetingId ? await api.getMeetingSource(initialSourceId, initialMeetingId, controller.signal) : await api.getSource(initialSourceId, initialProjectId, controller.signal);
      if (initialMeetingId && initialContextRevision !== null && initialContextRevision !== undefined) {
        const context = await api.getMeetingContext(initialMeetingId, controller.signal);
        if (context.revision !== initialContextRevision) throw new Error("这条历史引用已过期：本场资料范围已变化。请重新提问，或单独核对资料库。");
      }
      if ((initialVersionId && value.versionId !== initialVersionId) || (initialContentHash && value.contentHash !== initialContentHash)) throw new Error("资料版本已经变化，旧引用已过期，未替换为新版本。");
      if (controller.signal.aborted || dirtyRef.current) return;
      pendingSourceRef.current = value; setProjectId(value.projectId); setSelectedId(value.documentId);
    })().catch((e) => { if (!controller.signal.aborted) setError(`无法打开引用的原版本：${message(e)}`); });
    return () => controller.abort();
  }, [api, initialContentHash, initialContextRevision, initialMeetingId, initialProjectId, initialSourceId, initialVersionId,
    dirtyRef, pendingSourceRef, setProjectId, setSelectedId, setError]);
}

function libraryCommands(state: State) {
  const { api, project, projectId, busy, dirty, projectEditing, setBusy, setError, setExporting, setNotice, setName, folder,
    detail, setDescription, setTargetFolder, setFile, setText, setSourceMeetingId, setForm, guard, form, name,
    description, setProjects, setProjectId, setFolderId, setSelectedId, resetPage, targetFolder, setFolders, file, setJob,
    refreshList, text, manualKind, sourceMeetingId, setDetail, setLibraryView, setShowProjectTools, setQuery, setSearch } = state;
  const act = async (action: () => Promise<void>) => { setBusy(true); setError(null); try { await action(); } catch (e) { setError(message(e)); } finally { setBusy(false); } };
  const exportProject = () => {
    if (!projectId || !api.exportProject || busy || dirty || projectEditing) return;
    setExporting(true);
    void act(async () => {
      try { await api.exportProject!(projectId); setNotice("项目资料已交给浏览器下载。"); }
      finally { setExporting(false); }
    });
  };
  const openForm = (kind: FormKind) => guard(() => {
    const initial = initialForm(kind, project, folder, detail);
    setName(initial.name); setDescription(initial.description); setTargetFolder(initial.parent);
    setFile(null); setText(""); setSourceMeetingId(""); setError(null); setForm(kind);
  });
  const startProject = () => openForm("project");
  const openCreated = (id: string) => {
    setQuery(""); setSearch(""); setFolderId(targetFolder || null); setSelectedId(id); resetPage(); refreshList();
  };
  const submitForm = async () => {
    await act(async () => {
      if (form === "project") { const value = await api.createProject(name.trim(), description.trim()); setProjects((x) => [...x, value]); setProjectId(value.id); setFolderId(null); setSelectedId(null); setShowProjectTools(false); setLibraryView("documents"); setQuery(""); setSearch(""); resetPage(); }
      else if (form === "project-edit" && project) { const value = await api.updateProject(project.id, project.revision, { name: name.trim(), description: description.trim() }); setProjects((x) => x.map((p) => p.id === value.id ? value : p)); }
      else if (form === "folder" && projectId) { const value = await api.createFolder(projectId, name.trim(), targetFolder || null); setFolders((x) => [...x, value]); setFolderId(value.id); resetPage(); }
      else if (form === "folder-edit" && folder) { const value = await api.updateFolder(folder.id, folder.revision, { name: name.trim(), parentId: targetFolder || null }); setFolders((x) => x.map((f) => f.id === value.id ? value : f)); }
      else if (form === "file" && projectId && file) { const value = await api.importDocument(file, projectId, targetFolder || null, name.trim() || undefined, true); openCreated(value.document.id); setJob(value.job); setNotice("正在提取文字…"); }
      else if (form === "text" && projectId) { const value = await api.createDocument({ autoConfirm: true, projectId, folderId: targetFolder || null, title: name.trim(), content: text, kind: manualKind, sourceMeetingId: manualKind === "meeting_document" ? sourceMeetingId.trim() || null : null }); openCreated(value.document.id); setNotice(value.document.status === "active" ? "已保存，后续会议可直接使用。" : "文字待核对，请检查后保存。"); }
      else if (form === "document-edit" && detail) { const value = await api.updateDocument(detail.document.id, detail.document.revision, { title: name.trim(), folderId: targetFolder || null }); setDetail({ ...detail, document: value }); refreshList(); }
      else throw new Error("请先选择项目与资料。");
      setForm(null);
    });
  };
  const titleMap: Record<FormKind, string> = { project: "新建项目", "project-edit": "编辑项目", folder: "新建文件夹", "folder-edit": "编辑文件夹", file: "导入文件", text: "添加文本资料", "document-edit": "编辑资料信息" };
  const formValid = form === "file" ? Boolean(file) : Boolean(name.trim()) && (form !== "text" || Boolean(text.trim()));
  return { act, exportProject, openForm, startProject, submitForm, titleMap, formValid };
}

type Commands = ReturnType<typeof libraryCommands>;

function sourceLookup({ detail, version, project, api, setSource }: State, act: Commands["act"]) {
  return (spanId: string) => void act(async () => {
    if (!detail || !version) return;
    if (version.id === detail.document.activeVersionId && detail.document.status === "active" && project?.archivedAtMs === null) {
      setSource(await api.getSource(spanId, detail.document.projectId));
    } else {
      const span = version.spans.find((x) => x.id === spanId); if (!span) throw new Error("当前版本中未找到这一段原文。");
      setSource({ sourceType: "document", sourceId: span.id, documentId: detail.document.id, projectId: detail.document.projectId, title: detail.document.title, versionId: version.id, version: version.number, contentHash: version.contentHash, ordinal: span.ordinal, quote: span.text, locator: span.locator });
    }
  });
}

function editorCommands(state: State, { act }: Commands) {
  const { api, selectedRef, setVersions, setMoreVersions, refreshList, setConflict, installDetail, detail, version, content,
    setNotice, dirty, setDetail, setVersion, setDirty, setSelectedId, guard, setContent, setSource } = state;
  const refreshVersions = async (id: string) => {
    const history = await api.listVersions(id);
    if (selectedRef.current !== id) return;
    setVersions(history.items);
    setMoreVersions(history.hasMore);
    refreshList();
  };
  const adoptLatest = (snapshot: DocumentSnapshot) => {
    setConflict(null);
    installDetail(snapshot.detail, snapshot.version);
    void act(() => refreshVersions(snapshot.detail.document.id));
  };
  const save = async (resolved?: DocumentSnapshot) => act(async () => {
    const base = resolved?.detail ?? detail;
    const current = resolved?.version ?? version;
    if (!base || !current || !content.trim()) throw new Error("请先补全资料文字。");
    const { document } = base;
    setConflict(null);
    setNotice(null);
    try {
      if (dirty || resolved) {
        const saved = await api.saveVersion(document.id, content, document.revision, current.id, true);
        if (saved.document.activeVersionId !== saved.version.id) throw new Error("新版本尚未生效，请刷新后核对。");
        installDetail({ document: saved.document, version: saved.version, latestDraftVersionId: null }, saved.version);
      } else {
        const active = await api.confirmVersion(document.id, current.id, document.revision);
        installDetail({ document: active, version: current, latestDraftVersionId: null }, current);
      }
      setNotice("已保存，后续会议可直接使用。");
    } catch (e) {
      if (!e || typeof e !== "object" || !("status" in e) || e.status !== 409) throw e;
      const latest = await api.getDocument(document.id);
      const latestVersion = await readCurrentVersion(api, latest);
      if (!latestVersion || latest.document.status === "deleted") throw e;
      if (selectedRef.current === document.id) setConflict({ detail: latest, version: latestVersion });
      return;
    }
    await refreshVersions(document.id);
  });
  const updateStatus = (status: "active" | "disabled" | "deleted") => act(async () => {
    if (!detail) return; const value = await api.updateDocument(detail.document.id, detail.document.revision, { status });
    if (status === "deleted") { setSelectedId(null); setNotice("资料已删除。"); }
    else { setDetail({ ...detail, document: value }); setNotice(status === "disabled" ? "资料已停用。" : "资料已重新启用。"); }
    refreshList();
  });
  const selectVersion = (id: string) => guard(() => void act(async () => { if (!detail) return; const value = await api.getVersion(detail.document.id, id); setVersion(value); setContent(value.content); setDirty(false); setSource(null); }));
  const locate = sourceLookup(state, act);
  const historical = Boolean(version && detail?.document.activeVersionId && version.id !== detail.document.activeVersionId && version.confirmedAtMs !== null);
  return { save, updateStatus, adoptLatest, selectVersion, locate, historical };
}

type EditorCommands = ReturnType<typeof editorCommands>;
interface PanelProps { state: State; commands: Commands }

function ProjectTree({ state, commands }: PanelProps) {
  const { projectId, guard, setProjectId, setFolderId, setSelectedId, setFolders, setDocuments, resetPage, projects,
    showArchived, setShowArchived, showProjectTools, setShowProjectTools, projectCursor, busy, api, setProjects,
    setProjectCursor, project, dirty, projectEditing, setConfirmation, exporting, folderId, orderedFolders, folder,
    startMeeting, libraryView, setNotice, setQuery, setSearch } = state;
  const { openForm, act, exportProject } = commands;
  return <aside className="knowledge-tree library-project-tree" aria-label="项目与文件夹">
          <label>项目<select aria-label="选择项目" value={projectId ?? ""} onChange={(e) => {
            const nextProjectId = e.currentTarget.value || null;
            if (nextProjectId === projectId) return;
            guard(() => {
              setProjectId(nextProjectId); setFolderId(null); setSelectedId(null);
              setFolders([]); setDocuments([]); setShowProjectTools(false); setQuery(""); setSearch(""); setNotice(null); resetPage();
            });
          }}><option value="">选择项目</option>{projects.filter((x) => showArchived || x.archivedAtMs === null).map((x) => <option key={x.id} value={x.id}>{x.name}{x.archivedAtMs !== null ? "（已归档）" : ""}</option>)}</select></label>
          <button type="button" className="library-tools-toggle" aria-expanded={showProjectTools}
            onClick={() => setShowProjectTools((shown) => !shown)}>{showProjectTools ? "收起" : "管理"}</button>
          {startMeeting && <button type="button" className="knowledge-primary library-start" onClick={startMeeting}>为此项目开始会议</button>}
          {showProjectTools && <div className="library-management">
          <label className="knowledge-check"><input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />显示归档项目</label>
          {project ? <><div className="knowledge-actions"><button type="button" onClick={() => openForm("project-edit")}>编辑项目</button><button type="button" disabled={busy || dirty || projectEditing} onClick={() => setConfirmation({ text: project.archivedAtMs === null ? "归档此项目？资料会保留。" : "恢复此项目？", action: () => void act(async () => { const value = await api.updateProject(project.id, project.revision, { archived: project.archivedAtMs === null }); setProjects((x) => x.map((p) => p.id === value.id ? value : p)); setShowArchived(true); }) })}>{project.archivedAtMs === null ? "归档" : "恢复"}</button></div>{project.description ? <p className="knowledge-muted">{project.description}</p> : null}
            {api.exportProject && <button type="button" disabled={busy || dirty || projectEditing} onClick={exportProject}>
              <Download size={15} />{exporting ? "正在导出…" : "导出项目资料"}
            </button>}
            {folder && <button type="button" onClick={() => openForm("folder-edit")}>改名或移动当前文件夹</button>}
          </> : null}
          </div>}
          {projectCursor ? <button type="button" disabled={busy} onClick={() => void act(async () => { const page = await api.listProjects(projectCursor); setProjects((x) => [...x, ...page.items]); setProjectCursor(page.hasMore ? page.nextCursor : null); })}>加载更多项目</button> : null}
          {project && libraryView === "documents" ? <>
            <div className="knowledge-tree-heading"><strong>文件夹</strong><button type="button" disabled={project.archivedAtMs !== null} onClick={() => openForm("folder")} aria-label="新建文件夹"><FolderPlus size={17} /></button></div>
            <button type="button" className={`knowledge-folder${folderId === null ? " is-selected" : ""}`} onClick={() => guard(() => { setFolderId(null); resetPage(); })}><Folder size={16} />项目全部资料</button>
            {orderedFolders.map(({ folder: item, depth }) => <button key={item.id} type="button" className={`knowledge-folder${folderId === item.id ? " is-selected" : ""}`} style={{ paddingLeft: `${12 + depth * 14}px` }} onClick={() => guard(() => { setFolderId(item.id); resetPage(); })}><Folder size={16} />{item.name}</button>)}
          </> : !project ? <p className="knowledge-muted">新建或选择一个项目。</p> : null}
  </aside>;
}

function LibraryIndex({ state, commands }: PanelProps) {
  const { projectId, folder, project, guard, refreshList, query, setQuery, resetPage, loading, documents, selectedId,
    setSelectedId, setSource, previousCursors, setCursor, setPreviousCursors, nextCursor, cursor, setNotice } = state;
  const { openForm } = commands;
  return <section className="knowledge-index" aria-label="资料列表">
          <div className="knowledge-list-controls"><h2>{folder?.name ?? "项目资料"}</h2><div className="knowledge-actions"><button type="button" disabled={!projectId || project?.archivedAtMs !== null} onClick={() => openForm("file")}><Upload size={15} />导入文件</button><button type="button" disabled={!projectId || project?.archivedAtMs !== null} onClick={() => openForm("text")}><Plus size={15} />添加文本</button><button type="button" aria-label="刷新资料" onClick={refreshList}><RefreshCw size={15} /></button></div><input aria-label="搜索资料" placeholder="搜索资料标题" value={query} onChange={(e) => { setQuery(e.target.value); resetPage(); }} /></div>
          {loading ? <p className="knowledge-muted" role="status"><LoaderCircle className="spin" size={16} />正在加载资料</p> : !documents.length ? <p className="knowledge-muted">暂无匹配资料，可导入文件或添加文本。</p> : null}
          <div className="knowledge-document-list">{documents.map((item) => <button type="button" key={item.id} title={[item.title, item.filename].filter(Boolean).join(" · ")} className={`knowledge-document${selectedId === item.id ? " is-selected" : ""}`} onClick={() => guard(() => { setSelectedId(item.id); setSource(null); setNotice(null); })}><FileText size={18} /><span><strong>{item.title}</strong><DocumentSummary compact item={item} /><small>{statusLabel(item)}{item.filename ? ` · ${item.filename}` : ""}</small></span></button>)}</div>
          {(previousCursors.length > 0 || nextCursor) && (
          <div className="knowledge-pagination"><button type="button" disabled={!previousCursors.length || loading} onClick={() => { setCursor(previousCursors.at(-1) ?? null); setPreviousCursors((x) => x.slice(0, -1)); }}>上一页</button><span>第 {previousCursors.length + 1} 页</span><button type="button" disabled={!nextCursor || loading} onClick={() => { setPreviousCursors((x) => [...x, cursor]); setCursor(nextCursor); }}>下一页</button></div>
          )}
  </section>;
}

function LibraryEditor({ state, commands, editor }: PanelProps & { editor: EditorCommands }) {
  const { selectedId, detailLoading, detail, busy, dirty, project, version, previewSourceStale, guard, setConfirmation,
    setDirty, onOpenMeeting, job, api, setJob, setDetailReload, refreshList, versions, moreVersions, setVersions, setMoreVersions,
    content, setContent, source } = state;
  const { act, openForm } = commands;
  const { updateStatus, selectVersion, save, locate, historical } = editor;
  const readOnly = busy || project?.archivedAtMs !== null || previewSourceStale || ["disabled", "deleted"].includes(detail?.document.status ?? "");
  return <section key={selectedId} className="knowledge-editor" aria-label="资料预览与编辑">
          {detailLoading ? <p role="status">正在读取资料…</p> : !detail ? <div className="knowledge-empty"><FileText size={28} /><p>选择资料查看正文和历史版本。</p></div> : <>
            <header className="knowledge-editor-heading"><div><h2>{detail.document.title}</h2><p>{statusLabel(detail.document)}{detail.document.filename ? ` · ${detail.document.filename}` : ""}</p></div><button type="button" disabled={busy || dirty || project?.archivedAtMs !== null} onClick={() => openForm("document-edit")}>改名 / 移动</button></header>
            {version && !dirty && !previewSourceStale && version.id === (detail.document.summaryVersionId ?? detail.document.activeVersionId ?? detail.latestDraftVersionId)
              ? <DocumentSummary item={detail.document} /> : null}
            <div className="knowledge-actions"><button type="button" disabled={busy || project?.archivedAtMs !== null || detail.document.status === "deleted" || !detail.document.activeVersionId} onClick={() => guard(() => void updateStatus(detail.document.status === "disabled" ? "active" : "disabled"))}>{detail.document.status === "disabled" ? "重新启用" : "停用资料"}</button><button type="button" disabled={busy || dirty || project?.archivedAtMs !== null || detail.document.status === "deleted"} onClick={() => setConfirmation({ text: "删除这份资料及其所有版本？删除后不再用于后续会议。", action: () => { setDirty(false); void updateStatus("deleted"); } })}>删除资料</button>{detail.document.sourceMeetingId ? <button type="button" onClick={() => guard(() => onOpenMeeting(detail.document.sourceMeetingId!))}>打开来源会议</button> : null}</div>
            {job && job.status !== "succeeded" ? <div className="knowledge-job" role="status"><strong>{job.status === "queued" ? "等待转换" : job.status === "running" ? "正在转换" : job.status === "cancelled" ? "转换已取消" : "转换未完成"}</strong>{job.status === "running" && <span>{progressLabel(job.progress)}</span>}{job.errorMessage ? <span>{job.errorMessage}</span> : null}{job.status === "failed" || job.status === "cancelled" ? <button type="button" disabled={busy || dirty} onClick={() => void act(async () => { setJob(await api.retryJob(job.id)); setDetailReload((x) => x + 1); refreshList(); })}>重试转换</button> : !inactiveJob(job) ? <button type="button" disabled={busy || dirty} onClick={() => void act(async () => { setJob(await api.cancelJob(job.id)); setDetailReload((x) => x + 1); refreshList(); })}>取消转换</button> : null}</div> : null}
            {["needs_ocr", "unavailable", "failed"].includes(detail.document.importStatus) ? <p className="knowledge-alert">{detail.document.importStatus === "needs_ocr" ? "这份 PDF 没有可提取的文字，请上传文字版。" : detail.document.importStatus === "unavailable" ? "暂时无法提取文字，请重试或上传文本。" : "文件转换失败。可以重试，或改用文字版文件。"}</p> : null}
            {version ? <>{previewSourceStale ? <p className="knowledge-alert" role="alert">原来源已修改或删除，请核对后重新加入。</p> : null}
              <label className="knowledge-version-select">历史版本<select aria-label="查看资料版本" value={version.id} onChange={(e) => selectVersion(e.target.value)}>{!versions.some((x) => x.id === version.id) ? <option value={version.id}>第 {version.number} 版</option> : null}{versions.map((x) => <option key={x.id} value={x.id}>第 {x.number} 版 · {x.id === detail.document.activeVersionId ? "当前生效" : x.confirmedAtMs !== null ? "历史版本" : "待核对"}</option>)}</select>{moreVersions ? <button type="button" disabled={busy} onClick={() => void act(async () => { const page = await api.listVersions(detail.document.id, Math.min(...versions.map((x) => x.number))); setVersions((x) => [...x, ...page.items]); setMoreVersions(page.hasMore); })}>更早版本</button> : null}</label>
              {detail.document.errorCode && detail.document.importStatus === "extracted" && detail.document.status === "draft" && (
                <p className="knowledge-alert">{detail.document.errorMessage}</p>
              )}
              {dirty ? <p className="knowledge-muted">有未保存修改。</p>
                : historical ? <p className="knowledge-muted">正在查看历史版本，编辑后可保存为新版。</p> : null}
              <textarea aria-label="转换文本" value={content} readOnly={readOnly}
                onChange={(e) => { setContent(e.target.value); setDirty(e.target.value !== version.content); }} />
              <div className="knowledge-actions">
                <button type="button" className="knowledge-primary" disabled={readOnly || !content.trim() || (!dirty && version.id === detail.document.activeVersionId)}
                  onClick={() => void save()}>{busy ? "正在保存…" : historical && !dirty ? "恢复此版本" : "保存"}</button>
              </div>
              {version.spans.length ? <details className="knowledge-sources"><summary>原文定位 · {version.spans.length} 段</summary>{version.spans.map((span) => <button type="button" key={span.id} disabled={busy} onClick={() => locate(span.id)}><strong>{sourceLocation(span.locator)} · 段落 {span.ordinal + 1}</strong><span>{span.text}</span></button>)}</details> : null}
              {source ? <section className="knowledge-source" aria-label="原文来源"><h3>{source.title} · 第 {source.version} 版 · {sourceLocation(source.locator)}</h3><blockquote>{source.quote}</blockquote><p>{detail.document.status === "disabled" ? "资料已停用。" : source.versionId === detail.document.activeVersionId && project?.archivedAtMs === null ? "当前版本来源" : "历史来源"}</p></section> : null}
            </> : detail.document.importStatus !== "pending" ? <p className="knowledge-muted">尚无可检查的转换文字。</p> : null}
          </>}
  </section>;
}

function LibraryDialogs({ state, commands, editor }: PanelProps & { editor: EditorCommands }) {
  const { form, error, name, setName, description, setDescription, orderedFolders, editFolderExcluded, targetFolder,
    setTargetFolder, setFile, setError, manualKind, setManualKind, sourceMeetingId, setSourceMeetingId, text, setText,
    busy, setForm, guard, conflict, content, setConflict, confirmation, setConfirmation } = state;
  const { titleMap, submitForm, formValid } = commands;
  const { save, adoptLatest } = editor;
  return <>
    {form ? <div className="knowledge-modal-backdrop" hidden={!!confirmation} style={confirmation ? { display: "none" } : undefined}><section role="dialog" aria-modal="true" aria-label={titleMap[form]} className="knowledge-modal"><h2>{titleMap[form]}</h2>{error ? <p className="knowledge-alert" role="alert">{error}</p> : null}<form onSubmit={(e) => { e.preventDefault(); void submitForm(); }}>
      <label>{form === "file" ? "资料标题（可选）" : "名称"}<input autoFocus aria-label={form === "file" ? "资料标题（可选）" : "名称"} maxLength={200} value={name} onChange={(e) => setName(e.target.value)} /></label>
      {form === "project" || form === "project-edit" ? <label>项目说明<textarea value={description} onChange={(e) => setDescription(e.target.value)} maxLength={2000} /></label> : <label>{form === "folder" || form === "folder-edit" ? "上级文件夹" : "存放文件夹"}<select aria-label={form === "folder" || form === "folder-edit" ? "上级文件夹" : "存放文件夹"} value={targetFolder} onChange={(e) => setTargetFolder(e.target.value)}><option value="">项目根目录</option>{orderedFolders.filter((x) => !editFolderExcluded.has(x.folder.id)).map(({ folder: item, depth }) => <option key={item.id} value={item.id}>{"　".repeat(depth)}{item.name}</option>)}</select></label>}
      {form === "file" ? <><label>选择文件<input type="file" aria-label="选择资料文件" accept=".txt,.md,.docx,.pdf" onChange={(e) => { const candidate = e.target.files?.[0] ?? null; if (candidate && candidate.size > 20 * 1024 * 1024) { setFile(null); setError("文件超过 20 MiB，请拆分后导入。"); } else { setFile(candidate); setError(null); } }} /></label><p>支持 TXT、MD、DOCX、文本 PDF，每份不超过 20 MB。</p></> : null}
      {form === "text" ? <><label>资料类型<select aria-label="文本资料类型" value={manualKind} onChange={(e) => setManualKind(e.target.value as "note" | "meeting_document")}><option value="note">文本资料</option><option value="meeting_document">已修正会议文稿</option></select></label>{manualKind === "meeting_document" ? <label>来源会议编号（可选）<input aria-label="来源会议编号（可选）" value={sourceMeetingId} onChange={(e) => setSourceMeetingId(e.target.value)} /></label> : null}<label>资料正文<textarea aria-label="资料正文" value={text} onChange={(e) => setText(e.target.value)} /></label></> : null}
      <div className="knowledge-actions"><button type="button" disabled={busy} onClick={() => guard(() => setForm(null))}>取消</button><button type="submit" className="knowledge-primary" disabled={busy || !formValid}>{busy ? "正在保存…" : form === "file" ? "开始导入" : "保存"}</button></div>
    </form></section></div> : null}
    {conflict ? <DraftConflictDialog
      title="资料版本冲突"
      local={content}
      latest={conflict.version.content}
      saveLabel="保存我的修改为新版"
      onKeepLocal={() => void save(conflict)}
      onUseLatest={() => adoptLatest(conflict)}
      onCancel={() => setConflict(null)}
    /> : null}
    {confirmation ? <div className="knowledge-modal-backdrop"><section role="dialog" aria-modal="true" aria-label="确认操作" className="knowledge-modal"><h2>确认操作</h2><p>{confirmation.text}</p><div className="knowledge-actions"><button type="button" autoFocus onClick={() => setConfirmation(null)}>取消</button><button type="button" className="knowledge-primary" onClick={() => { const action = confirmation.action; setConfirmation(null); action(); }}>继续</button></div></section></div> : null}
  </>;
}

export function KnowledgeLibrary(props: Props) {
  const state = useLibraryState(props);
  useCatalog(state);
  usePageProtection(state);
  useSelectedDocument(state);
  useLinkedSource(state);
  const commands = libraryCommands(state);
  const editor = editorCommands(state, commands);
  const { guard, onOpenMeetings, onOpenNotes, onOpenCapabilities, activeMeeting, onOpenActiveMeeting, error, form, setError,
    setProjectReload, setDetailReload, refreshList, notice, setNotice, libraryView, setLibraryView, project, refresh,
    projectApi, projectId, startMeeting, onOpenMeeting, openProjectDocument, setProjectEditing } = state;
  const { startProject } = commands;
  return <div className="product-app product-app--knowledge">
    <ProductNavigation active="knowledge" onOpenMeetings={() => guard(onOpenMeetings)} onOpenNotes={() => guard(onOpenNotes)} onOpenCapabilities={() => guard(onOpenCapabilities)} activeMeeting={activeMeeting} onOpenActiveMeeting={onOpenActiveMeeting ? () => guard(onOpenActiveMeeting) : undefined} />
    <div className="knowledge-shell">
      <header className="knowledge-header"><div><span className="eyebrow">本地资料</span><h1><Library size={25} />资料库</h1><p>按项目整理资料，开会时直接引用。</p></div><button type="button" onClick={startProject}><Plus size={16} />新建项目</button></header>
      {error && !form ? <div className="knowledge-alert" role="alert">{error}<button type="button" onClick={() => guard(() => { setError(null); setProjectReload((x) => x + 1); setDetailReload((x) => x + 1); refreshList(); })}>刷新重试</button></div> : null}
      {notice ? <div className="knowledge-notice" role="status">{notice}<button type="button" aria-label="关闭提示" onClick={() => setNotice(null)}>×</button></div> : null}
      <ProjectNavigation view={libraryView} onSelect={(view) => guard(() => setLibraryView(view))}
        projectId={project?.archivedAtMs === null ? project.id : undefined} refresh={refresh}
        hasOutcomes={!!projectApi} />
      <main className="knowledge-layout">
        <ProjectTree state={state} commands={commands} />
        {libraryView === "meetings" ? <ProjectMeetingsPanel key={projectId} projectId={projectId}
          onStartMeeting={startMeeting} onOpenMeeting={(id) => guard(() => onOpenMeeting(id))} />
        : libraryView === "project" && projectApi ? projectId ?
          <ProjectWorkspace embedded key={projectId} api={projectApi}
            projectId={projectId} archived={project?.archivedAtMs !== null} onDocument={openProjectDocument}
            onMeeting={(id) => guard(() => onOpenMeeting(id))} onEditingChange={setProjectEditing} />
          : <section className="project-workspace"><p>请选择一个项目查看决策与待办。</p></section>
        : <>
          <LibraryIndex state={state} commands={commands} />
          <LibraryEditor state={state} commands={commands} editor={editor} />
        </>}
      </main>
    </div>
    <LibraryDialogs state={state} commands={commands} editor={editor} />
  </div>;
}
