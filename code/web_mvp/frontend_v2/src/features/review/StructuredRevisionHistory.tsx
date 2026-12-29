import { Eye, LoaderCircle, X } from "lucide-react";
import type { ReviewDocumentKind, ReviewDocumentRevision } from "../../domain/events";
import { documentNames } from "./reviewJobs";
import type { useReviewRevisions } from "./useReviewRevisions";

interface StructuredRevisionHistoryProps {
  kind: ReviewDocumentKind;
  revisions: ReviewDocumentRevision[];
  loading: boolean;
  error: string | null;
  visibleRevision: number | null;
  onSelect(revision: number | null): void;
  onClose(): void;
}

function revisionContentJson(content: unknown): string {
  try {
    return JSON.stringify(content, null, 2);
  } catch {
    return String(content);
  }
}

function StructuredRevisionHistory({
  kind,
  revisions,
  loading,
  error,
  visibleRevision,
  onSelect,
  onClose,
}: StructuredRevisionHistoryProps) {
  const label = documentNames[kind];
  return (
    <section className="review-revision-history" aria-label={`${label}版本历史`}>
      <div>
        <strong>{label}版本历史</strong>
        <button className="icon-button icon-button--small" type="button" onClick={onClose} aria-label={`关闭${label}版本历史`}>
          <X size={14} />
        </button>
      </div>
      {loading ? <p role="status"><LoaderCircle className="spin" size={14} />正在读取版本</p> : null}
      {!loading && !error && revisions.length === 0 ? <p>尚无历史版本</p> : null}
      {error ? <p className="inline-error">{error}</p> : null}
      {revisions.map((revision) => {
        const expanded = visibleRevision === revision.revision;
        return (
          <article key={`${revision.revision}-${revision.createdAtMs}`}>
            <strong>版本 {revision.revision}</strong>
            <span>{revision.source === "user_final" ? "用户最终稿" : revision.source === "ai_generated" ? "AI 初稿" : revision.author}</span>
            <span className="document-heading-actions">
              <time>{revision.createdAtMs ? new Intl.DateTimeFormat("zh-CN", { dateStyle: "short", timeStyle: "short" }).format(revision.createdAtMs) : "时间未知"}</time>
              <button
                className="icon-button icon-button--small"
                type="button"
                aria-label={`${expanded ? "收起" : "查看"}版本 ${revision.revision} 内容`}
                aria-expanded={expanded}
                title={expanded ? "收起版本内容" : "查看版本内容"}
                onClick={() => onSelect(expanded ? null : revision.revision)}
              >
                <Eye size={14} />
              </button>
            </span>
            {expanded ? (
              <pre
                aria-label={`${label}版本 ${revision.revision} 内容`}
                style={{ gridColumn: "1 / -1", overflowWrap: "anywhere", whiteSpace: "pre-wrap" }}
              >
                {revisionContentJson(revision.contentJson)}
              </pre>
            ) : null}
          </article>
        );
      })}
    </section>
  );
}

interface HistoryProps {
  kind: ReviewDocumentKind;
  history: ReturnType<typeof useReviewRevisions>;
}

export function DocumentHistory({ kind, history }: HistoryProps) {
  return history.revisionHistoryKind === kind ? <StructuredRevisionHistory kind={kind} {...history} /> : null;
}
