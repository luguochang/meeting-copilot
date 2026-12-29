import { MessageSquareText, NotebookPen, ScanText } from "lucide-react";
import type { TranscriptSelection, TranscriptSelectionAction } from "./TranscriptPane";
import "../../styles/meetingInteraction.css";

interface Props {
  selection: TranscriptSelection;
  onAsk(selection: TranscriptSelection, action: TranscriptSelectionAction): void;
  onSave?(selection: TranscriptSelection): void | Promise<void>;
}

export function ParagraphActions({ selection, onAsk, onSave }: Props) {
  return (
    <div className="paragraph-actions" role="group" aria-label="这段会议文字">
      <button type="button" aria-label="解释" title="解释" onClick={() => onAsk(selection, "explain")}>
        <ScanText size={15} aria-hidden />
      </button>
      <button type="button" aria-label="问 AI" title="问 AI" onClick={() => onAsk(selection, "ask")}>
        <MessageSquareText size={15} aria-hidden />
      </button>
      {onSave && (
        <button type="button" aria-label="记笔记" title="记笔记" onClick={() => void onSave(selection)}>
          <NotebookPen size={15} aria-hidden />
        </button>
      )}
    </div>
  );
}
