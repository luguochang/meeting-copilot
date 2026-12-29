import { Archive, ArchiveRestore, ArrowUpRight, FileText, LoaderCircle, Plus, Search, Trash2 } from "lucide-react";
import { useEffect, useRef } from "react";
import type { MeetingApi } from "../../api/client";
import type { KnowledgeApi } from "../../api/knowledge";
import { ProductNavigation, type ActiveMeetingNavigation } from "../../components/ProductNavigation";
import type { DocumentSourceEvidence, MeetingHistoryItem, MeetingNote } from "../../domain/events";
import { DraftConflictDialog } from "../knowledge-library/DraftConflictDialog";
import { SourceEvidenceList } from "../knowledge-library/SourceEvidenceList";
import { SourceLibraryImport } from "../knowledge-library/SourceLibraryImport";
import { ProviderSettingsControl } from "../settings/ProviderSettingsControl";
import { useNotesCenter } from "./useNotesCenter";
import "./notesCenter.css";

interface NotesCenterProps {
  onOpenKnowledgeDocument?: (target: { documentId: string; projectId: string }) => void;
  knowledgeApi?: KnowledgeApi;
  onKnowledgeSource?: (value: DocumentSourceEvidence) => void;
  api: MeetingApi;
  onOpenMeetings: () => void;
  onOpenMeeting: (meetingId: string) => void;
  onOpenEvidence: (meetingId: string, segmentId: string) => void;
  onOpenCapabilities?: () => void;
  onOpenKnowledge?: () => void;
  activeMeeting?: ActiveMeetingNavigation | null;
  onOpenActiveMeeting?: () => void;
}

type Center = ReturnType<typeof useNotesCenter>;
type EditorProps = { center: Center; actions: NotesCenterProps; note: MeetingNote };

const updatedLabel = new Intl.DateTimeFormat("zh-CN", {
  month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
});

function origin(meetings: MeetingHistoryItem[], note: MeetingNote) {
  if (note.standalone) return "独立笔记";
  if (!note.meetingId) return "原会议已删除";
  return meetings.find(item => item.meetingId === note.meetingId)?.title || "未命名会议";
}

function NotesPages({ list, locked }: Center) {
  const { pages, setPages, next, loading } = list;
  if (pages.length === 1 && !next) return null;
  return <div className="knowledge-pagination">
    <button type="button" disabled={locked || loading || pages.length === 1}
      onClick={() => setPages(items => items.slice(0, -1))}>上一页笔记</button>
    <span>第 {pages.length} 页</span>
    <button type="button" disabled={locked || loading || !next}
      onClick={() => setPages(items => [...items, next])}>下一页笔记</button>
  </div>;
}

function NotesIndex({ center }: { center: Center }) {
  const { meetings, list, draft, locked, busy } = center;
  const { filters, filter, loading, selected, notes, pages } = list;
  const filtered = filters.query || filters.meetingId || filters.status === "archived" || pages.length > 1;
  return <aside className="notes-index" aria-label="笔记列表">
    <div className="notes-index-controls">
      <label className="notes-search">
        <Search size={15} aria-hidden="true" />
        <input disabled={locked} value={filters.query} onChange={(e) => filter({ query: e.target.value })}
          placeholder="搜索笔记" aria-label="搜索笔记" />
      </label>
      <select disabled={locked} value={filters.meetingId} onChange={(e) => filter({ meetingId: e.target.value })}
        aria-label="按会议筛选笔记">
        <option value="">全部来源</option>
        {meetings.map(meeting => <option value={meeting.meetingId} key={meeting.meetingId}>{meeting.title || "未命名会议"}</option>)}
      </select>
      <div className="notes-status-switch" role="group" aria-label="笔记状态">
        <button type="button" disabled={locked} aria-pressed={filters.status === "active"} onClick={() => filter({ status: "active" })}>当前</button>
        <button type="button" disabled={locked} aria-pressed={filters.status === "archived"} onClick={() => filter({ status: "archived" })}>已归档</button>
      </div>
    </div>
    <div className="notes-list">
      {loading && <p className="notes-empty"><LoaderCircle className="spin" size={18} />正在加载笔记</p>}
      {!loading && !notes.length && filtered && <p className="notes-empty">没有匹配的笔记</p>}
      {notes.map(note => <button key={note.noteId} type="button" disabled={busy || loading}
        className={`notes-list-item${note.noteId === selected?.noteId ? " is-selected" : ""}`}
        onClick={() => draft.guard(() => list.select(note.noteId))}>
        <strong>{note.title}</strong>
        <span>{note.body}</span>
        <small>{origin(meetings, note)} · {updatedLabel.format(note.updatedAtMs)}</small>
      </button>)}
    </div>
    <NotesPages {...center} />
  </aside>;
}

function NoteToolbar({ center, actions, note }: EditorProps) {
  const { draft, meetings, dirty, locked, busy, changeStatus } = center;
  const archived = note.status === "archived";
  const pending = busy || center.list.loading;
  const archiveLabel = archived ? "恢复笔记" : "归档笔记";
  const saveLabel = { saving: "正在保存", error: "保存失败", saved: "已保存", idle: "自动保存" };
  return <header className="note-editor-toolbar">
    {note.meetingId ? <button type="button" className="note-meeting-link"
      onClick={() => draft.guard(() => note.meetingId && actions.onOpenMeeting(note.meetingId))}>
      <span>{origin(meetings, note)}</span><ArrowUpRight size={14} />
    </button> : <span className="note-origin">{origin(meetings, note)}</span>}
    <span className={`note-save-state note-save-state--${draft.saveState}`} role="status">
      {dirty && draft.saveState === "saved" ? "自动保存" : saveLabel[draft.saveState]}
    </span>
    {actions.knowledgeApi?.importNote && <button className="secondary-button note-import-button" type="button"
      disabled={pending || !draft.body.trim() || archived || note.evidenceStatus === "stale"}
      onClick={() => draft.guard(() => center.setImporting(true))}>加入项目资料</button>}
    <button type="button" className="icon-button icon-button--small" disabled={locked || pending} title={archiveLabel}
      aria-label={archiveLabel} onClick={() => changeStatus(archived ? "active" : "archived")}>
      {archived ? <ArchiveRestore size={16} /> : <Archive size={16} />}
    </button>
    <button type="button" className="icon-button icon-button--small" disabled={locked || pending}
      onClick={() => changeStatus("deleted")} title="删除笔记" aria-label="删除笔记">
      <Trash2 size={16} />
    </button>
  </header>;
}

function NoteSources({ center, actions, note }: EditorProps) {
  const count = note.evidence.length + (note.sourceEvidence?.length ?? 0);
  const stale = note.evidenceStatus === "stale";
  if (!count && !stale) return null;
  const { guard } = center.draft;
  const open = actions.onKnowledgeSource;
  return <section className="note-evidence-list" aria-label="笔记依据">
    <h2>原文依据 · {count} 条</h2>
    {stale && <p className="inline-error">原回答依据已变化，请核对后再使用。</p>}
    {note.sourceEvidence?.length ? <SourceEvidenceList evidence={note.sourceEvidence} api={actions.knowledgeApi}
      meetingId={note.meetingId ?? ""} onTranscript={(id) => guard(() => note.meetingId && actions.onOpenEvidence(note.meetingId, id))}
      onDocument={open && ((source) => guard(() => open(source)))} stale={stale} /> : null}
    {note.evidence.map(item => <button type="button" key={item.ordinal} disabled={!item.meetingId}
      onClick={() => guard(() => item.meetingId && actions.onOpenEvidence(item.meetingId, item.segmentId))}>
      <span>{item.startMs === null ? "原文" : `${Math.floor(item.startMs / 60_000)}:${String(Math.floor(item.startMs / 1_000) % 60).padStart(2, "0")}`}</span>
      <q>{item.quote}</q>
      <ArrowUpRight size={14} />
    </button>)}
  </section>;
}

function Editor(props: EditorProps) {
  const { draft, setDirty, busy, focusId, setFocusId } = props.center;
  const { note } = props;
  const title = useRef<HTMLInputElement>(null);
  const readOnly = busy || props.center.list.loading;
  useEffect(() => {
    if (!readOnly && focusId === note.noteId && draft.title === note.title) {
      title.current?.select();
      setFocusId(null);
    }
  }, [draft.title, focusId, note.noteId, note.title, readOnly, setFocusId]);
  return <>
    <NoteToolbar {...props} />
    <input ref={title} className="note-title-input" readOnly={readOnly} value={draft.title}
      onChange={(e) => { if (readOnly) return; draft.setTitle(e.target.value); setDirty(true); }}
      aria-label="笔记标题" maxLength={200} placeholder="笔记标题" />
    <textarea className="note-body-input" readOnly={readOnly} value={draft.body}
      onChange={(e) => { if (readOnly) return; draft.setBody(e.target.value); setDirty(true); }}
      aria-label="笔记正文" placeholder="写下你的想法…" />
    <NoteSources {...props} />
  </>;
}

function NotesDialogs({ center, actions }: { center: Center; actions: NotesCenterProps }) {
  const { draft, list: { selected }, importing, setImporting } = center;
  const { compared, guard } = draft;
  const { knowledgeApi, onOpenKnowledgeDocument: open } = actions;
  return <>
    {compared && <DraftConflictDialog title="笔记版本冲突" local={draft.title + "\n" + draft.body}
      latest={"最新已保存内容：" + compared.title + "\n" + compared.body} saveLabel="确认按我的编辑继续保存"
      onKeepLocal={() => draft.resolve(true)} onUseLatest={() => draft.resolve(false)}
      onCancel={() => draft.compare(null)} />}
    {importing && selected && knowledgeApi && <SourceLibraryImport api={knowledgeApi}
      source={{ kind: "note", id: selected.noteId, version: selected.version }}
      onClose={() => setImporting(false)} onOpenDocument={open && (target => guard(() => open(target)))} />}
  </>;
}

export function NotesCenter(actions: NotesCenterProps) {
  const center = useNotesCenter(actions.api);
  const { list, draft, busy, error, dirty } = center;
  const { guard } = draft;
  return <div className="product-app product-app--notes">
    <ProductNavigation active="notes" onOpenMeetings={() => guard(actions.onOpenMeetings)}
      onOpenCapabilities={() => guard(actions.onOpenCapabilities)} onOpenKnowledge={() => guard(actions.onOpenKnowledge)}
      activeMeeting={actions.activeMeeting} onOpenActiveMeeting={() => guard(actions.onOpenActiveMeeting)} />
    <div className="notes-shell">
      <header className="notes-header">
        <div><h1>笔记</h1><p>记录想法，回看会议原文，整理为项目资料。</p></div>
        <div className="notes-header-actions">
          <ProviderSettingsControl />
          <button type="button" className="primary-button" onClick={center.create}
            disabled={busy || list.loading || !actions.api.createNote}>
            <Plus size={16} aria-hidden="true" />新建笔记
          </button>
        </div>
      </header>
      <main className="notes-layout">
        <NotesIndex center={center} />
        <section className="note-editor" aria-label="笔记编辑器">
          {list.selected ? <Editor center={center} actions={actions} note={list.selected} /> : !list.loading &&
            <div className="note-editor-empty note-editor-empty--guide">
              <FileText size={24} /><p>{list.notes.length ? "从左侧选择一条笔记" : "收藏会中副驾建议、划词摘录，或随时新建一条笔记。"}</p>
            </div>}
          {error && !draft.compared && <div className="inline-error note-editor-error" role="alert">
            {error}
            {dirty && draft.saveState === "error" && actions.api.getNote &&
              <button type="button" onClick={() => void draft.readLatest()}>读取最新版本，保留我的编辑</button>}
          </div>}
        </section>
      </main>
    </div>
    <NotesDialogs center={center} actions={actions} />
  </div>;
}
