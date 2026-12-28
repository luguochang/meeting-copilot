import { FolderPlus } from "lucide-react";
import { useState } from "react";
import type { ArchiveResult } from "../../api/knowledgeClosure";
import type { ReviewDocumentKind } from "../../domain/events";
import { ArchiveToProjectDialog } from "./ArchiveToProjectDialog";
import { ReviewProjectActions, type ReviewProjectActionsProps } from "./ReviewProjectActions";

export function ReviewArchiveButton({ onOpen }: { onOpen(): void }) {
  return (
    <button type="button" className="secondary-button review-archive-button" aria-haspopup="dialog" onClick={onOpen}>
      <FolderPlus size={15} aria-hidden />
      归档到项目
    </button>
  );
}

interface Props extends ReviewProjectActionsProps {
  open: boolean;
  onClose(): void;
  onOpenProject?(id: string): void;
  onRefresh?(): Promise<void> | void;
}

export function ReviewArchiveArea({ open, onClose, onRefresh, onOpenProject, ...actions }: Props) {
  const [expandedOnce, setExpandedOnce] = useState(false);
  const [archive, setArchive] = useState<{ kind: ReviewDocumentKind; jobId: string | null; revision: number }>();
  function sync(kind: ReviewDocumentKind, result: ArchiveResult) {
    setArchive((previous) => ({ kind, jobId: result.reconcile_job_id, revision: (previous?.revision ?? 0) + 1 }));
    return onRefresh?.();
  }

  return <>
    {open && <ArchiveToProjectDialog {...actions} onClose={onClose} onOpenProject={onOpenProject} onArchived={sync} />}
    <details className="review-project-disclosure"
      onToggle={(event) => { if (event.currentTarget.open) setExpandedOnce(true); }}>
      <summary>项目归档与资料复用</summary>
      {expandedOnce && <ReviewProjectActions {...actions} key={archive?.revision ?? 0}
        initialKind={archive?.kind} initialJobId={archive?.jobId} />}
    </details>
  </>;
}
