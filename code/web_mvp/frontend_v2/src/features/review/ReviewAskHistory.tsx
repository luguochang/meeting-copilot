import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import type { MeetingApi } from "../../api/client";
import type { KnowledgeApi } from "../../api/knowledge";
import type { CopilotCard } from "../../domain/copilotV2";
import { CopilotV2Card } from "../live-meeting/CopilotV2Card";
import type { AskAiThread, DocumentSourceEvidence, MeetingNote } from "../../domain/events";
import { SourceEvidenceList } from "../knowledge-library/SourceEvidenceList";
import { SaveAskNoteButton } from "../notes/SaveAskNoteButton";

interface ReviewAskHistoryProps {
  api: Pick<MeetingApi, "getAskThreads" | "listNotes" | "createNote">;
  meetingId: string;
  cards?: CopilotCard[];
  knowledgeApi?: KnowledgeApi;
  onEvidence(segmentId: string): void;
  onKnowledgeSource?(source: DocumentSourceEvidence, meetingId?: string): void;
}

export function ReviewAskHistory(props: ReviewAskHistoryProps) {
  const { api, meetingId, cards = [], onEvidence } = props;
  const [notes, setNotes] = useState<MeetingNote[]>([]);

  useEffect(() => {
    if (!api.listNotes) return;
    const controller = new AbortController();
    void api.listNotes({ meetingId, status: "all" }, controller.signal).then((notes) => {
      if (!controller.signal.aborted) setNotes((current) => {
        const byId = new Map(current.map((note) => [note.noteId, note]));
        for (const note of notes) byId.set(note.noteId, note);
        return [...byId.values()];
      });
    }).catch(() => undefined);
    return () => controller.abort();
  }, [api, meetingId]);

  return <>
    {cards.length > 0 && <section className="review-copilot-history" aria-label="实时副驾">
      <h2>实时副驾 <small>{cards.length} 条</small></h2>
      {cards.map((card) => (
        <CopilotV2Card key={card.id} card={card} api={api} meetingId={meetingId} notes={notes}
          onEvidence={onEvidence} onSaved={(note) => setNotes((current) => [...current, note])} />
      ))}
    </section>}
    {api.getAskThreads && <ManualQuestions {...props} notes={notes} />}
  </>;
}

function ManualQuestions({ api, meetingId, knowledgeApi, onEvidence, onKnowledgeSource, notes }:
  ReviewAskHistoryProps & { notes: MeetingNote[] }) {
  const [threads, setThreads] = useState<AskAiThread[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const savedNotes = new Set(notes.flatMap((note) => note.sourceMessageId ? [note.sourceMessageId] : []));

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
                <div><ReactMarkdown skipHtml disallowedElements={["img"]} unwrapDisallowed>{message.content}</ReactMarkdown></div>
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
