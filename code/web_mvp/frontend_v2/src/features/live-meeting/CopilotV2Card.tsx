import { Check, CornerDownRight, NotebookPen } from "lucide-react";
import { memo, useState } from "react";
import ReactMarkdown from "react-markdown";
import type { MeetingApi } from "../../api/client";
import { isTranscriptEvidence } from "../../api/sourceEvidence";
import { copilotLabels, type CopilotCard } from "../../domain/copilotV2";
import type { MeetingNote, TranscriptSourceEvidence } from "../../domain/events";
import { formatTranscriptOffset } from "../../domain/formatTranscriptOffset";
import "../../styles/copilotV2.css";

interface Props {
  card: CopilotCard;
  api: Pick<MeetingApi, "createNote">;
  meetingId: string;
  notes: MeetingNote[];
  onSaved(note: MeetingNote): void;
  onEvidence(segmentId: string): void;
  onFollowUp?(card: CopilotCard): void;
  streaming?: boolean;
}

function meetingTime(range: CopilotCard["timeRangeMs"]) {
  if (!range || range.startMs === null || range.endMs === null || range.endMs < range.startMs) return "";
  return `${formatTranscriptOffset(range.startMs)}–${formatTranscriptOffset(range.endMs)}`;
}

interface Excerpts {
  label: string;
  quotes: Set<string>;
}

function groupSources(evidence: CopilotCard["evidence"]) {
  const groups = new Map<string, Excerpts | TranscriptSourceEvidence>();
  for (const item of evidence) {
    if (isTranscriptEvidence(item)) {
      groups.set("transcript:" + item.segmentId, item);
      continue;
    }
    // Project state can refer to a document without being an excerpt from it.
    const key = item.sourceType === "document"
      ? JSON.stringify([item.projectId, item.documentId, item.version])
      : item.sourceType + ":" + item.sourceId;
    const group = groups.get(key);
    if (group && "quotes" in group) group.quotes.add(item.quote);
    else groups.set(key, { label: `${item.title} v${item.version}`, quotes: new Set([item.quote]) });
  }
  return groups;
}

function Sources({ card, onEvidence }: Pick<Props, "card" | "onEvidence">) {
  const [open, setOpen] = useState("");
  if (!card.evidence.length) {
    return card.groundingMode === "reference" ? <small className="copilot-v2__reference">参考建议</small> : null;
  }
  const groups = groupSources(card.evidence);
  const selected = groups.get(open);
  return <footer className="copilot-v2__sources">
    <div className="copilot-v2__sources-row">
      <span>依据</span>
      {Array.from(groups, ([key, item], index) => {
        if ("segmentId" in item) {
          const label = item.startMs === null ? `原话 ${index + 1}` : formatTranscriptOffset(item.startMs);
          return <button type="button" key={key} title={item.quote}
            aria-label={`会议原话 · ${label}`} onClick={() => onEvidence(item.segmentId)}>{label}</button>;
        }
        const count = item.quotes.size;
        const label = count > 1 ? `${item.label}（${count} 处）` : item.label;
        return <button type="button" key={key} aria-expanded={open === key}
          title={label} aria-label={`资料原文 · ${label}`}
          onClick={() => setOpen(open === key ? "" : key)}>{label}</button>;
      })}
    </div>
    {selected && "quotes" in selected && Array.from(selected.quotes, (quote) =>
      <blockquote key={quote}>{quote}</blockquote>)}
  </footer>;
}

function SaveNote({ api, card, notes, meetingId, onSaved, streaming }: Omit<Props, "onEvidence">) {
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const { headline, body, speakableLine, evidence, kind } = card;
  const reply = speakableLine && !body.includes(speakableLine) ? speakableLine : "";
  // Document provenance belongs in the text; the notes API accepts transcript anchors only.
  const sources = evidence.flatMap((source) => isTranscriptEvidence(source)
    ? [] : [`《${source.title}》v${source.version} · ${source.quote}`]);
  const noteTitle = `实时副驾 · ${headline || copilotLabels[kind]}`.slice(0, 200);
  const noteBody = [body, reply, card.groundingMode === "reference" ? "参考建议" : "", ...sources].filter(Boolean).join("\n\n");
  const saved = notes.some((note) => note.meetingId === meetingId && note.status !== "deleted"
    && note.title === noteTitle && note.body === noteBody);

  const save = async () => {
    if (!api.createNote || saving || saved) return;
    setSaving(true);
    setFailed(false);
    try {
      const note = await api.createNote(meetingId, {
        title: noteTitle, body: noteBody, sourceKind: "manual",
        evidence: evidence.filter(isTranscriptEvidence).map((item) => ({ ...item, transcriptSeq: item.transcriptSeq || null })),
      });
      onSaved(note);
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  };

  return <>
    <button type="button" disabled={streaming || saving || saved} onClick={() => void save()}>
      {saved ? <Check size={14} aria-hidden="true" /> : <NotebookPen size={14} aria-hidden="true" />}
      {saved ? "已存笔记" : saving ? "正在保存" : "存为笔记"}
    </button>
    {failed && <span className="inline-error" role="alert">笔记保存失败，请重试。</span>}
  </>;
}

// Never load model-supplied images or let a generated link impersonate a verified citation.
const MarkdownBody = memo(function MarkdownBody({ body }: { body: string }) {
  return <div className="copilot-v2__markdown">
    <ReactMarkdown skipHtml disallowedElements={["img", "a"]} unwrapDisallowed>{body}</ReactMarkdown>
  </div>;
});

// A provider can emit a second protocol header in one job. Preserve its prose
// under a subheading; only the server's verified evidence can create anchors.
function displayBody(body: string, streaming: boolean) {
  let text = body;
  if (streaming) {
    const lastLine = body.slice(body.lastIndexOf("\n") + 1);
    if ("@@CARD ".startsWith(lastLine) || lastLine.startsWith("@@CARD ")) {
      text = body.slice(0, body.length - lastLine.length);
    }
  }
  // Explicit protocol citations are redundant with Sources. Bare T1/K1 can be real product names.
  const withoutRefs = text.replace(/[（([][ \t]*refs[ \t]*=[ \t]*[TK]\d+(?:[ \t]*[,，][ \t]*[TK]\d+)*[ \t]*[）)\]]/gi, "");
  const visible = streaming ? withoutRefs.replace(/[（([][ \t]*refs[ \t]*=[ \t\dTK,，]*$/i, "") : withoutRefs;
  return visible.replace(/^@@CARD[ \t]+kind=\w+[ \t]+headline=([^\r\n]*?)[ \t]+refs=[^\r\n]*$/gm,
    (_, title: string) => title.trim() ? "\n#### " + title.trim() + "\n" : "");
}

export function CopilotV2Card(props: Props) {
  const { api, onEvidence, onFollowUp, streaming = false } = props;
  const card = { ...props.card, body: displayBody(props.card.body, streaming) };
  const { headline, body, speakableLine, kind } = card;
  const time = meetingTime(card.timeRangeMs);
  const reply = speakableLine && !body.includes(speakableLine) ? speakableLine : "";
  return <article className="copilot-v2__card" data-kind={kind} data-card-id={card.id}
    data-job-id={card.jobId} aria-busy={streaming}>
    <div className="copilot-v2__heading">
      <div className="copilot-v2__meta">
        <span className="copilot-v2__badge">{copilotLabels[kind]}</span>
        {time && <span className="copilot-v2__time">{time}</span>}
      </div>
      <div className="copilot-v2__actions">
        {onFollowUp && <button type="button" disabled={streaming} onClick={() => onFollowUp(card)}>
          <CornerDownRight size={14} aria-hidden="true" />继续追问
        </button>}
        {api.createNote && <SaveNote {...props} card={card} />}
      </div>
    </div>
    {headline && headline !== body && headline !== reply && <h3>{headline}</h3>}
    <MarkdownBody body={body} />
    {reply && <blockquote>{reply}</blockquote>}
    {streaming ? <span className="copilot-v2__cursor" aria-hidden="true" /> : <Sources card={card} onEvidence={onEvidence} />}
  </article>;
}
