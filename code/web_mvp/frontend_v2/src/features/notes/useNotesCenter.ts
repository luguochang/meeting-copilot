import { useCallback, useEffect, useRef, useState } from "react";
import type { MeetingApi } from "../../api/client";
import type { MeetingHistoryItem, MeetingNote, MeetingNoteStatus } from "../../domain/events";
import { useNoteDraftSave } from "./useNoteDraftSave";

type Filters = { meetingId: string; query: string; status: "active" | "archived" };
const defaults: Filters = { meetingId: "", query: "", status: "active" };
const pageSize = 50;

function useMeetings(api: MeetingApi) {
  const [meetings, setMeetings] = useState<MeetingHistoryItem[]>([]);
  useEffect(() => {
    let cancelled = false;
    void api.listMeetings().then((history) => {
      if (!cancelled) setMeetings(history.meetings);
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [api]);
  return meetings;
}

function useNotesIndex(api: MeetingApi, dirty: boolean, setError: (error: string | null) => void) {
  const [notes, setNotes] = useState<MeetingNote[]>([]);
  const [selectedId, select] = useState<string | null>(null);
  const [filters, setFilters] = useState(defaults);
  const [pages, setPages] = useState<(string | null)[]>([null]);
  const [next, setNext] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const cursor = pages.at(-1) ?? null;

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const load = async () => {
      const input = { ...filters, meetingId: filters.meetingId || null, limit: api.listNotesPage ? pageSize : 300 };
      const result = api.listNotesPage
        ? await api.listNotesPage({ ...input, cursor }, signal)
        : { items: await api.listNotes?.(input, signal) ?? [], nextCursor: null, hasMore: false };
      if (signal.aborted || dirtyRef.current) return;
      setNext(result.hasMore ? result.nextCursor : null);
      setNotes(result.items);
      select((id) => result.items.some((note) => note.noteId === id) ? id : result.items[0]?.noteId ?? null);
    };
    setLoading(true);
    setError(null);
    const timer = window.setTimeout(() => {
      void load().catch((error) => {
        if (!signal.aborted) setError(error instanceof Error ? error.message : "笔记加载失败");
      }).finally(() => { if (!signal.aborted) setLoading(false); });
    }, 160);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [api, cursor, filters, setError]);

  const filter = (changes: Partial<Filters>) => {
    setLoading(true);
    setFilters({ ...filters, ...changes });
    setPages([null]);
    setNext(null);
  };
  const insert = (note: MeetingNote) => {
    if (cursor || filters.meetingId || filters.query || filters.status !== "active" || notes.length >= pageSize) {
      filter(defaults);
    }
    setNotes((items) => [note, ...items]);
    select(note.noteId);
  };
  const selected = notes.find((item) => item.noteId === selectedId) ?? null;
  const replace = (saved: MeetingNote) => setNotes(rows => rows.map(n => n.noteId === saved.noteId ? saved : n));
  const remove = (id: string) => {
    setNotes(rows => rows.filter(n => n.noteId !== id));
    select(null);
    if (notes.length === 1 && cursor) setPages(items => items.slice(0, -1));
  };
  return { notes, selected, select, filters, filter, replace, insert, remove, loading, pages, setPages, next };
}

type Index = ReturnType<typeof useNotesIndex>;

function useNoteDraft(api: MeetingApi, list: Index, dirty: boolean, setDirty: (value: boolean) => void,
  setError: (message: string | null) => void) {
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [compared, compare] = useState<MeetingNote | null>(null);
  const currentId = useRef<string | null>(null);
  const note = list.selected;
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  useEffect(() => {
    const changed = currentId.current !== (note?.noteId ?? null);
    if (!changed && dirtyRef.current) return;
    currentId.current = note?.noteId ?? null;
    setTitle(note?.title ?? "");
    setBody(note?.body ?? "");
    setDirty(false);
    if (changed) setSaveState("idle");
  }, [note?.body, note?.noteId, note?.title, setDirty]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const readLatest = useCallback(async () => {
    if (!note || !api.getNote) return;
    try {
      const latest = await api.getNote(note.noteId);
      if (currentId.current === latest.noteId && dirtyRef.current) compare(latest);
    } catch (error) {
      setError(error instanceof Error ? error.message : "最新笔记读取失败。");
    }
  }, [api, note, setError]);
  const resolve = (keepLocal: boolean) => {
    if (!compared || compared.noteId !== note?.noteId) return;
    list.replace(compared);
    if (!keepLocal) {
      setTitle(compared.title);
      setBody(compared.body);
      setDirty(false);
    }
    setError(null);
    compare(null);
    setSaveState(keepLocal ? "idle" : "saved");
  };
  const guard = useNoteDraftSave({
    api, selectedNote: note, title, body, dirty, saveState, setSaveState, setError, readLatest,
    onSaved(updated, complete) {
      list.replace(updated);
      if (complete) setDirty(false);
    },
  });
  return { title, setTitle, body, setBody, saveState, compared, compare, readLatest, resolve, guard };
}

export function useNotesCenter(api: MeetingApi) {
  const meetings = useMeetings(api);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [focusId, setFocusId] = useState<string | null>(null);
  const list = useNotesIndex(api, dirty, setError);
  const draft = useNoteDraft(api, list, dirty, setDirty, setError);
  const [importing, setImporting] = useState(false);
  const selected = list.selected;
  const mutate = async (action: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (error) {
      setError(error instanceof Error ? error.message : "笔记更新失败，请重试。");
    } finally {
      setBusy(false);
    }
  };
  const create = () => draft.guard(() => void mutate(async () => {
    if (!api.createNote) throw new Error("当前版本不支持新建笔记。");
    const fresh = await api.createNote(null, { title: "未命名笔记", body: "", sourceKind: "manual" });
    list.insert(fresh);
    setFocusId(fresh.noteId);
  }));
  const changeStatus = (status: MeetingNoteStatus) => void mutate(async () => {
    if (!selected) return;
    if (status === "deleted" && api.deleteNote) {
      await api.deleteNote(selected.noteId, selected.version);
    } else if (api.updateNote) {
      await api.updateNote(selected.noteId, selected.version, { status });
    } else {
      throw new Error("当前版本不支持更改笔记状态。");
    }
    list.remove(selected.noteId);
  });
  return { list, draft, meetings, dirty, setDirty, error, busy, create, focusId, setFocusId, importing, setImporting,
    changeStatus, locked: busy || dirty || draft.saveState === "saving" };
}
