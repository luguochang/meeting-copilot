import { createPortal } from "react-dom";
import { useModalDialog } from "../../components/useModalDialog";
import { FolderPlus, X } from "lucide-react";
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
  const [more, setMore] = useState(false);
  const [archive, setArchive] = useState<{ kind: ReviewDocumentKind; jobId: string | null }>();
  function sync(kind: ReviewDocumentKind, result: ArchiveResult) {
    setArchive({ kind, jobId: result.reconcile_job_id });
    return onRefresh?.();
  }

  if (!open) return null;
  if (more) return <ArchiveOptions {...actions} initialKind={archive?.kind} initialJobId={archive?.jobId}
    onClose={() => { setMore(false); onClose(); }} />;
  return <ArchiveToProjectDialog {...actions} onClose={onClose} onOpenProject={onOpenProject}
    onArchived={sync} onMore={() => setMore(true)} />;
}

function ArchiveOptions({ onClose, ...props }: ReviewProjectActionsProps & { onClose(): void }) {
  const dialog = useModalDialog(true, onClose, false);
  const { onOpenDocument, onOpenProposals } = props;
  return createPortal(
    <div className="archive-overlay">
      <section className="archive-dialog archive-dialog--options" ref={dialog} role="dialog"
        aria-modal="true" aria-label="更多资料操作" tabIndex={-1}>
        <header>
          <h2>更多资料操作</h2>
          <button className="icon-button" type="button" aria-label="关闭资料操作" onClick={onClose}>
            <X size={17} />
          </button>
        </header>
        <div className="archive-dialog-body">
          <ReviewProjectActions {...props}
            onOpenDocument={onOpenDocument && ((target) => { onClose(); onOpenDocument(target); })}
            onOpenProposals={onOpenProposals && ((projectId) => { onClose(); onOpenProposals(projectId); })} />
        </div>
      </section>
    </div>,
    document.body,
  );
}
