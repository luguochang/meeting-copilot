import { useState } from "react";
import { Check, NotebookPen } from "lucide-react";
import type { MeetingApi } from "../../api/client";
import { isTranscriptEvidence } from "../../api/sourceEvidence";
import type { AskAiMessage } from "../../domain/events";

export function SaveAskNoteButton({ api, message, alreadySaved, onSaved }: {
  api: Pick<MeetingApi, "createNote">;
  message: AskAiMessage;
  alreadySaved: boolean;
  onSaved?(): void;
}) {
  const [saving, setSaving] = useState(false);
  const [savedHere, setSavedHere] = useState(false);
  const [error, setError] = useState("");
  const saved = alreadySaved || savedHere || message.pinnedKind === "note";
  if (!api.createNote || message.role !== "assistant" || message.status !== "completed"
    || message.evidenceStatus === "stale" || message.errorClass === "EvidenceSuperseded") return null;

  const save = async () => {
    if (!api.createNote || saved || saving) return;
    setSaving(true);
    setError("");
    try {
      const note = await api.createNote(message.meetingId, {
        body: message.content, sourceKind: "ask_ai", sourceMessageId: message.messageId,
        evidence: message.evidence.filter(isTranscriptEvidence),
      });
      if (note.status === "deleted") throw new Error("这条回答的笔记已删除。");
      setSavedHere(true);
      onSaved?.();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "笔记保存失败，请重试。");
    } finally {
      setSaving(false);
    }
  };

  return <>
    <button type="button" aria-pressed={saved} disabled={saved || saving} onClick={() => void save()}>
      {saved ? <Check size={13} /> : <NotebookPen size={13} />}
      {saved ? "已存笔记" : saving ? "正在保存" : "存为笔记"}
    </button>
    {error && <span role="alert" className="inline-error">{error}</span>}
  </>;
}
