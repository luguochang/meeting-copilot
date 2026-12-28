import { useCallback, useEffect, useRef } from "react";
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

export function useNoteDraftSave(draft: Draft) {
  const latest = useRef(draft);
  latest.current = draft;
  const pending = useRef<Promise<boolean> | null>(null);
  const destination = useRef(0);

  // A second edit during a write must use the revision returned by that write.
  const write = useCallback(async () => {
    const { api, selectedNote, setError, setSaveState, readLatest } = latest.current;
    if (!selectedNote || !api.updateNote || latest.current.saveState === "error") return false;
    let version = selectedNote.version;
    try {
      while (latest.current.dirty) {
        const title = latest.current.title.trim();
        const body = latest.current.body.trim();
        if (!title || !body) {
          setError("请补全标题和正文后再切换。");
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
  }, []);

  const flush = useCallback(() => {
    pending.current ??= write().finally(() => { pending.current = null; });
    return pending.current;
  }, [write]);

  const guard = useCallback((action?: () => void) => {
    const target = ++destination.current;
    if (!latest.current.dirty && !pending.current) return action?.();
    void flush().then(ok => { if (ok && target === destination.current) action?.(); });
  }, [flush]);

  const { title, body, dirty, saveState } = draft;
  useEffect(() => {
    if (!dirty || saveState === "error" || !title.trim() || !body.trim()) return;
    const timer = window.setTimeout(() => void flush(), 700);
    return () => window.clearTimeout(timer);
  }, [body, dirty, flush, saveState, title]);

  useEffect(() => {
    if (!dirty) return;
    const original = window.location.href;
    const state = window.history.state;
    const onBack = (event: PopStateEvent) => {
      event.stopImmediatePropagation();
      const target = window.location.href;
      const nextState = event.state;
      window.history.replaceState(state, "", original);
      guard(() => {
        window.history.replaceState(nextState, "", target);
        window.removeEventListener("popstate", onBack, true);
        window.dispatchEvent(new PopStateEvent("popstate", { state: nextState }));
      });
    };
    window.addEventListener("popstate", onBack, true);
    return () => window.removeEventListener("popstate", onBack, true);
  }, [dirty, guard]);

  return guard;
}
