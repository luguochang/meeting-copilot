import { useRef, useState } from "react";
import type { ReviewDocumentKind, ReviewDocumentRevision } from "../../domain/events";
import type { ReviewWorkspaceProps } from "./reviewTypes";
import { documentNames } from "./reviewJobs";

export function useReviewRevisions({ onLoadDocumentRevisions }: ReviewWorkspaceProps) {
  const loadDocumentRevisions = onLoadDocumentRevisions ?? (async () => []);
  const [revisionHistoryKind, setRevisionHistoryKind] = useState<ReviewDocumentKind | null>(null);
  const [documentRevisions, setDocumentRevisions] = useState<ReviewDocumentRevision[]>([]);
  const [documentRevisionsLoading, setDocumentRevisionsLoading] = useState(false);
  const [documentRevisionsError, setDocumentRevisionsError] = useState<string | null>(null);
  const [visibleDocumentRevision, setVisibleDocumentRevision] = useState<number | null>(null);
  const revisionRequestGenerationRef = useRef(0);

  const showDocumentRevisions = async (kind: ReviewDocumentKind) => {
    const generation = revisionRequestGenerationRef.current + 1;
    revisionRequestGenerationRef.current = generation;
    setRevisionHistoryKind(kind);
    setDocumentRevisions([]);
    setVisibleDocumentRevision(null);
    setDocumentRevisionsError(null);
    setDocumentRevisionsLoading(true);
    try {
      const revisions = await loadDocumentRevisions(kind);
      if (revisionRequestGenerationRef.current === generation) setDocumentRevisions(revisions);
    } catch (error) {
      if (revisionRequestGenerationRef.current === generation) {
        setDocumentRevisionsError(error instanceof Error ? error.message : `${documentNames[kind]}版本历史加载失败`);
      }
    } finally {
      if (revisionRequestGenerationRef.current === generation) setDocumentRevisionsLoading(false);
    }
  };

  const closeDocumentRevisions = () => {
    revisionRequestGenerationRef.current += 1;
    setRevisionHistoryKind(null);
    setDocumentRevisionsLoading(false);
    setVisibleDocumentRevision(null);
  };
  return {
    loadDocumentRevisions, showDocumentRevisions, revisionHistoryKind,
    revisions: documentRevisions, loading: documentRevisionsLoading, error: documentRevisionsError,
    visibleRevision: visibleDocumentRevision, onSelect: setVisibleDocumentRevision, onClose: closeDocumentRevisions,
  };
}
