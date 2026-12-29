import { useState } from "react";
import { useDismissablePopover } from "../../components/useDismissablePopover";
import type { MeetingExportFormat } from "../../api/client";
import type { ReviewWorkspaceProps } from "./reviewTypes";
import type { useReviewEditors } from "./useReviewEditors";

export function useReviewExport(
  { onExport }: ReviewWorkspaceProps,
  saved: ReturnType<typeof useReviewEditors>["saveStates"],
) {
  const [exportMenuOpen, setExportMenuOpen] = useState(false);
  const exportMenu = useDismissablePopover<HTMLButtonElement, HTMLDivElement>(
    exportMenuOpen,
    () => setExportMenuOpen(false),
  );
  const [exporting, setExporting] = useState<MeetingExportFormat | null>(null);
  const [exportNotice, setExportNotice] = useState<{ text: string; error: boolean } | null>(null);

  const exportMeeting = async (format: MeetingExportFormat) => {
    if (exporting) return;
    setExportMenuOpen(false);
    const saveStates = Object.values(saved);
    if (saveStates.some((value) => value !== "saved")) {
      setExportNotice({
        text: saveStates.includes("saving") ? "修改正在保存，请保存完成后再导出。" : "还有修改尚未保存，请先在对应文档完成编辑或重试保存，再导出。",
        error: true,
      });
      return;
    }
    setExporting(format);
    setExportNotice(null);
    try {
      await onExport(format);
      setExportNotice({
        text: `已导出 ${format === "json" ? "JSON" : format === "docx" ? "Word 文档" : "Markdown"}`,
        error: false,
      });
    } catch (error) {
      setExportNotice({
        text: error instanceof Error ? error.message : "会议导出失败",
        error: true,
      });
    } finally {
      setExporting(null);
    }
  };
  return { exportMenuOpen, setExportMenuOpen, exportMenu, exporting, exportNotice, setExportNotice, exportMeeting };
}
