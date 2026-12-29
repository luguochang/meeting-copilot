import { Check, FileCheck2, ListTodo, Quote } from "lucide-react";
import type { ComponentProps } from "react";
import ReactMarkdown from "react-markdown";
import type { MeetingApi } from "../../api/client";
import type { KnowledgeApi } from "../../api/knowledge";
import { isTranscriptEvidence } from "../../api/sourceEvidence";
import type { AskAiMessage } from "../../domain/events";
import { SourceEvidenceList } from "../knowledge-library/SourceEvidenceList";
import { SaveAskNoteButton } from "../notes/SaveAskNoteButton";

type EntityKind = "decision_candidate" | "action_item";

interface Props {
  message: AskAiMessage;
  meetingId: string;
  api: MeetingApi;
  knowledgeApi?: KnowledgeApi;
  onDocument?: ComponentProps<typeof SourceEvidenceList>["onDocument"];
  onEvidence(id: string): void;
  savedEntityKeys: Set<string>;
  savedNote: boolean;
  onSaved(): void;
  onSaveEntity(message: AskAiMessage, kind: EntityKind): Promise<void>;
}

export function AskMessage(props: Props) {
  const { message, onEvidence, api, meetingId } = props;
  const assistant = message.role === "assistant";
  const stale = message.evidenceStatus === "stale" || message.errorClass === "EvidenceSuperseded";
  const segment = message.evidence.find(isTranscriptEvidence)?.segmentId;
  const saved = (kind: EntityKind) => message.pinnedKind === kind
    || props.savedEntityKeys.has(message.messageId + ":" + kind);

  return (
    <article className={"ask-ai-message ask-ai-message--" + message.role}>
      <span>{assistant ? "AI" : "你"}</span>
      <div>
        <ReactMarkdown skipHtml disallowedElements={["img"]}>
          {message.content || (message.status === "failed" ? "本次回答失败，请重试。" : "")}
        </ReactMarkdown>
      </div>
      {assistant && stale && (
        <p className="inline-error" role="status">回答依据已变化或移出范围，此回答已过期，保留内容仅供历史核对。请重新提问。</p>
      )}
      {assistant && !stale && message.evidenceStatus === "unknown" && <p>这一历史回答的依据版本未完整记录，请核对原文。</p>}
      {assistant && <SourceEvidenceList showBadges evidence={message.evidence} api={props.knowledgeApi}
        meetingId={meetingId} onTranscript={onEvidence} onDocument={props.onDocument} stale={stale} />}
      {assistant && message.status === "completed" && !stale && (
        <footer>
          {segment && <button type="button" onClick={() => onEvidence(segment)}><Quote size={13} />查看依据</button>}
          <SaveAskNoteButton api={api} message={message} alreadySaved={props.savedNote} onSaved={props.onSaved} />
          {(["decision_candidate", "action_item"] as const).map((kind) => {
            const decision = kind === "decision_candidate";
            const Icon = saved(kind) ? Check : decision ? FileCheck2 : ListTodo;
            return <button key={kind} type="button" onClick={() => void props.onSaveEntity(message, kind)}
              aria-pressed={saved(kind)} disabled={saved(kind) || !api.createMeetingEntity}>
              <Icon size={13} />{saved(kind) ? "已存" : "存为"}{decision ? "事实" : "行动项"}
            </button>;
          })}
        </footer>
      )}
    </article>
  );
}
