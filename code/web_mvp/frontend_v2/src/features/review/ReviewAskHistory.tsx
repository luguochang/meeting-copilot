import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import type { MeetingApi } from "../../api/client";
import type { KnowledgeApi } from "../../api/knowledge";
import type { AskAiThread, DocumentSourceEvidence } from "../../domain/events";
import { SourceEvidenceList } from "../knowledge-library/SourceEvidenceList";
import { SaveAskNoteButton } from "../notes/SaveAskNoteButton";

interface ReviewAskHistoryProps {
  api: Pick<MeetingApi, "getAskThreads" | "listNotes" | "createNote">;
  meetingId: string;
  knowledgeApi?: KnowledgeApi;
  onEvidence(segmentId: string): void;
  onKnowledgeSource?(source: DocumentSourceEvidence, meetingId?: string): void;
}

export function ReviewAskHistory({ api, meetingId, knowledgeApi, onEvidence, onKnowledgeSource }: ReviewAskHistoryProps) {
  const [threads, setThreads] = useState<AskAiThread[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [savedNotes, setSavedNotes] = useState<Set<string>>(new Set());

  useEffect(() => {
    if (!api.listNotes) return;
    const controller = new AbortController();
    void api.listNotes({ meetingId, status: "all" }, controller.signal).then((notes) => {
      if (!controller.signal.aborted) setSavedNotes(new Set(notes.flatMap((note) => note.sourceMessageId ? [note.sourceMessageId] : [])));
    }).catch(() => undefined);
    return () => controller.abort();
  }, [api, meetingId]);

  useEffect(() => {
    if (!api.getAskThreads) return;
    const controller = new AbortController();
    setThreads(null);
    setError("");
    void api.getAskThreads(meetingId, controller.signal).then((result) => {
      if (!controller.signal.aborted) setThreads(result);
    }).catch((cause) => {
      if (!controller.signal.aborted) setError(cause instanceof Error && cause.message ? cause.message : "无法读取手动问答。");
    });
    return () => controller.abort();
  }, [api, attempt, meetingId]);

  return (
    <section className="review-document" aria-label="手动问答">
      <h2>手动问答</h2>
      {error ? (
        <div role="alert">
          <p>{error}</p>
          <button type="button" onClick={() => setAttempt((current) => current + 1)}>重试读取手动问答</button>
        </div>
      ) : threads === null ? <p role="status">正在读取手动问答…</p>
        : threads.length === 0 ? <p>本场会议没有手动问答记录。</p> : null}
      {threads?.map((thread, index) => (
        <details key={thread.threadId} open={index === threads.length - 1}>
          <summary>{thread.title}</summary>
          {thread.messages.map((message) => {
            const stale = message.evidenceStatus === "stale" || message.errorClass === "EvidenceSuperseded";
            return (
              <article key={message.messageId} className={`ask-ai-message ask-ai-message--${message.role}`}>
                <span>{message.role === "user" ? "你" : "AI"}</span>
                <div><ReactMarkdown>{message.content}</ReactMarkdown></div>
                {message.role === "assistant" && (
                  <>
                    {message.status !== "completed" && <p>本次回答未完成。</p>}
                    {stale && <p>回答依据已变化，旧回答仅供核对。</p>}
                    {message.evidenceStatus === "unknown" && !stale && <p>这一历史回答的依据版本未完整记录，请核对原文。</p>}
                    <SourceEvidenceList showBadges evidence={message.evidence} api={knowledgeApi} meetingId={meetingId}
                      onTranscript={onEvidence} onDocument={onKnowledgeSource} stale={stale} />
                    <footer><SaveAskNoteButton api={api} message={message} alreadySaved={savedNotes.has(message.messageId)} /></footer>
                  </>
                )}
              </article>
            );
          })}
        </details>
      ))}
    </section>
  );
}
