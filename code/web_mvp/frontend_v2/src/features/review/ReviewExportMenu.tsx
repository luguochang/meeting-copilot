import { Download, FileJson, FileText, FileType2, LoaderCircle } from "lucide-react";
import { ReviewArchiveButton } from "./ReviewArchiveArea";
import type { useReviewExport } from "./useReviewExport";

export function ReviewExportMenu({ menu, onArchive }: {
  menu: ReturnType<typeof useReviewExport>;
  onArchive?: () => void;
}) {
  const { exportMenuOpen, setExportMenuOpen, exportMenu, exporting, exportMeeting } = menu;
  return (
    <div className="review-export-wrap">
      {onArchive && <ReviewArchiveButton onOpen={onArchive} />}
      <button
        ref={exportMenu.triggerRef}
        className="review-export-button"
        type="button"
        aria-label="导出会议"
        title="导出会议"
        aria-haspopup="menu"
        aria-expanded={exportMenuOpen}
        onClick={() => setExportMenuOpen((open) => !open)}
        disabled={Boolean(exporting)}
      >
        {exporting ? <LoaderCircle className="spin" size={15} /> : <Download size={15} />}
        <span>导出</span>
      </button>
      {exportMenuOpen ? (
        <div ref={exportMenu.popoverRef} className="review-export-menu" role="menu" aria-label="导出格式">
          <button type="button" role="menuitem" onClick={() => void exportMeeting("markdown")}>
            <FileText size={16} />Markdown
          </button>
          <button type="button" role="menuitem" onClick={() => void exportMeeting("docx")}>
            <FileType2 size={16} />Word 文档
          </button>
          <button type="button" role="menuitem" onClick={() => void exportMeeting("json")}>
            <FileJson size={16} />JSON
          </button>
        </div>
      ) : null}
    </div>
  );
}
