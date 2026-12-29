import { useCallback, useEffect, useRef } from "react";
import { useGuardedPopstate } from "../../components/useGuardedPopstate";
import type { MeetingApi } from "../../api/client";
import type { MeetingNote } from "../../domain/events";

type Draft = {
  api: MeetingApi;
  selectedNote: MeetingNote | null;
  title: string;
  body: string;
  dirty: boolean;
  saveState: "idle" | "saving" | "saved" | "error";
  setSaveState: (state: Draft["saveState"]) => void;
  setError: (message: string | null) => void;
  readLatest: () => Promise<void>;
  onSaved: (note: MeetingNote, complete: boolean) => void;
};

// A second edit during a write must use the revision returned by that write.
async function write(latest: { current: Draft }) {
  const { api, selectedNote, setError, setSaveState, readLatest } = latest.current;
  if (!selectedNote || !api.updateNote || latest.current.saveState === "error") return false;
  let version = selectedNote.version;
  try {
    while (latest.current.dirty) {
      const title = latest.current.title.trim();
      const body = latest.current.body.trim();
      if (!title || (!body && !selectedNote.standalone)) {
        setError(selectedNote.standalone ? "请先填写笔记标题。" : "请补全标题和正文后再切换。");
        setSaveState("idle");
        return false;
      }
      setSaveState("saving");
      const updated = await api.updateNote(selectedNote.noteId, version, { title, body });
      const current = latest.current;
      if (current.selectedNote?.noteId !== updated.noteId) return false;
      const complete = current.title.trim() === title && current.body.trim() === body;
      current.onSaved(updated, complete);
      if (complete) {
        setError(null);
        setSaveState("saved");
        return true;
      }
      version = updated.version;
    }
    return true;
  } catch (error) {
    setSaveState("error");
    setError(error instanceof Error ? error.message : "自动保存失败，已保留本地草稿。");
    if ((error as { status?: number } | null)?.status === 409) void readLatest();
    return false;
  }
}

export function useNoteDraftSave(draft: Draft) {
  const latest = useRef(draft);
  latest.current = draft;
  const pending = useRef<Promise<boolean> | null>(null);
  const destination = useRef(0);

  const flush = useCallback(() => {
    pending.current ??= write(latest).finally(() => { pending.current = null; });
    return pending.current;
  }, []);

  const guard = useCallback((action?: () => void) => {
    const target = ++destination.current;
    if (!latest.current.dirty && !pending.current) return action?.();
    void flush().then(ok => { if (ok && target === destination.current) action?.(); });
  }, [flush]);

  const { title, body, dirty, saveState, selectedNote } = draft;
  useEffect(() => {
    if (!dirty || saveState === "error" || !title.trim() || (!body.trim() && !selectedNote?.standalone)) return;
    const timer = window.setTimeout(() => void flush(), 700);
    return () => window.clearTimeout(timer);
  }, [body, dirty, flush, saveState, selectedNote?.standalone, title]);

  useGuardedPopstate(dirty, guard);
  return guard;
}
