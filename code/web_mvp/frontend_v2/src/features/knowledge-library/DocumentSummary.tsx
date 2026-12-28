import type { KnowledgeDocument } from "../../api/knowledge";

export function DocumentSummary({ item, compact = false }: { item: KnowledgeDocument; compact?: boolean }) {
  const summary = item.summaryText?.trim();
  const prefix = item.title.trim().replace(/\s+/g, " ") + "。";
  const text = summary?.startsWith(prefix) ? summary.slice(prefix.length).trim() : summary;
  if (!text || item.status === "deleted" || (item.sourceStatus && item.sourceStatus !== "current")) return null;
  const terms = item.keyTerms?.slice(0, compact ? 2 : 6);
  return <span className={compact ? "library-summary is-compact" : "library-summary"}>
    {!compact && <b>{item.summarySource === "llm" ? "AI 摘要" : "资料摘要"}</b>}
    <span className="library-summary-text">{text}</span>
    {terms && terms.length > 0 && <span className="library-terms">
      {terms.map((term) => <span key={term} title={term}>{term}</span>)}
    </span>}
  </span>;
}
