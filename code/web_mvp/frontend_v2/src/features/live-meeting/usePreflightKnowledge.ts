import { useEffect, useState } from "react";
import { ApiError } from "../../api/client";
import {
  EMPTY_KNOWLEDGE_SELECTION,
  type KnowledgeApi, type MeetingKnowledgeContext, type MeetingKnowledgeSelection,
} from "../../api/knowledge";

interface LoadedScope {
  saved: MeetingKnowledgeContext;
  selection: MeetingKnowledgeSelection;
}

function loadedScope(saved: MeetingKnowledgeContext): LoadedScope {
  const { projectId, folderId, documentIds } = saved;
  return { saved, selection: { projectId, folderId, documentIds } };
}

// Existing meetings already have a scope. Starting capture alone must never
// write a placeholder selection, bump the revision or invalidate prior sources.
export function usePreflightKnowledge(api: KnowledgeApi | undefined, meetingId: string | null, open: boolean) {
  const [scope, setScope] = useState<LoadedScope>();
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  useEffect(() => {
    setScope(undefined);
    setError("");
    if (!open || !api || !meetingId) return;
    const controller = new AbortController();
    const message = "会议资料范围读取失败，开始录音将保留原范围。";
    const timer = window.setTimeout(() => {
      controller.abort();
      setError(message);
    }, 6_000);
    void api.getMeetingContext(meetingId, controller.signal).then((context) => {
      if (controller.signal.aborted) return;
      if (context.meetingId !== meetingId) throw new Error(message);
      setScope(loadedScope(context));
    }).catch(() => {
      if (!controller.signal.aborted) setError(message);
    }).finally(() => window.clearTimeout(timer));
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [api, meetingId, open, reload]);

  if (!api || !meetingId) return null;
  const current = scope?.saved.meetingId === meetingId ? scope : undefined;
  const dirty = !!current && (current.saved.projectId !== current.selection.projectId
    || current.saved.folderId !== current.selection.folderId
    || JSON.stringify(current.saved.documentIds) !== JSON.stringify(current.selection.documentIds));
  const save = async (target: string) => {
    if (!current) return;
    if (error) throw new Error(error);
    const { saved, selection } = current;
    if (target !== saved.meetingId) throw new Error("会议已切换，请重新核对资料范围。");
    if (saved.projectId === selection.projectId && saved.folderId === selection.folderId
      && JSON.stringify(saved.documentIds) === JSON.stringify(selection.documentIds)) return;
    try {
      const result = await api.saveMeetingContext(target, selection, saved.revision);
      setScope((previous) => previous === current ? loadedScope(result) : previous);
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409) {
        const message = "会议资料范围已变更，请重新读取并核对后再开始。";
        setError(message);
        throw new Error(message);
      }
      throw failure;
    }
  };
  return {
    meetingId, error, save, dirty, ready: Boolean(current),
    selection: current?.selection ?? EMPTY_KNOWLEDGE_SELECTION,
    change: (selection: MeetingKnowledgeSelection) => { if (current) setScope({ ...current, selection }); },
    retry: () => setReload((value) => value + 1),
  };
}
