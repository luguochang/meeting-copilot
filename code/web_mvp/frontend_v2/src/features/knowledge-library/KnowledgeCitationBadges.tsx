import { useEffect, useId, useRef, useState } from "react";
import type { AskAiEvidence, ProjectDocumentSourceEvidence, ProjectStateSourceEvidence } from "../../domain/events";

type Citation = ProjectDocumentSourceEvidence | ProjectStateSourceEvidence;

function citationLabel(item: Citation) {
  if (item.sourceType === "project_state") {
    if (item.locator.kind === "decision") return "项目决策";
    if (item.locator.kind === "task") return "项目待办";
    return "项目状态";
  }
  const kind = item.retrievalMode === "document_summary" || item.locator.type === "document_summary" ? "资料摘要" : "资料原文";
  return `${kind} · ${item.title} v${item.version}`;
}

function citationDescription(item: Citation) {
  if (item.sourceType === "project_state") return item.title;
  if (item.summarySource === "extractive") return "摘录摘要";
  if (item.summarySource === "llm") return "AI 摘要";
  return citationLabel(item);
}

export function CitationQuote({ item, stale, inline = false }: { item: Citation; stale: boolean; inline?: boolean }) {
  return <>
    <strong>{inline ? citationDescription(item) : citationLabel(item)} · {stale ? "历史引用，已过期" : "回答时引用"}</strong>
    <blockquote>{item.quote}</blockquote>
  </>;
}

export function KnowledgeCitationBadges({ evidence, stale }: { evidence: AskAiEvidence[]; stale: boolean }) {
  const [expanded, setExpanded] = useState<string | null>(null);
  const quoteId = useId();
  const quote = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (expanded) quote.current?.scrollIntoView?.({ block: "nearest" });
  }, [expanded]);
  const citations = evidence.filter((item): item is Citation =>
    item.sourceType === "document" || item.sourceType === "project_state");
  if (!citations.length) return null;
  const selected = citations.find((item) => item.sourceId === expanded);
  return <div className="knowledge-citations">
    <div className="knowledge-citation-badges" role="group" aria-label="项目资料引用">
      {citations.map((item) => <button type="button" key={item.sourceId}
        aria-expanded={item.sourceId === expanded}
        aria-controls={quoteId} onClick={() => setExpanded(item.sourceId === expanded ? null : item.sourceId)}>
        {citationLabel(item)}
      </button>)}
    </div>
    <div ref={quote} hidden={!selected} id={quoteId} className="knowledge-citation-quote">
      {selected && <CitationQuote item={selected} stale={stale} inline />}
    </div>
  </div>;
}
