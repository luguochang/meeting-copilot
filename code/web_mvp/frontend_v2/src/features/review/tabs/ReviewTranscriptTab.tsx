import { History, Pencil, RefreshCw, X } from "lucide-react";
import { TranscriptPane } from "../../live-meeting/TranscriptPane";
import { segmentDomId } from "../../live-meeting/domIds";
import { DocumentHistory } from "../StructuredRevisionHistory";
import type { ReviewModel } from "../useReviewModel";

type TranscriptProps = Pick<ReviewModel, "props" | "transcript" | "correction" | "editors" | "status" | "history" | "navigation">;

function TranscriptHeading({ props, transcript, editors, history, correction, status }: TranscriptProps) {
  const { onReloadTranscript } = props;
  const { reviewSemanticParagraphs, transcriptEditor, toggleTranscriptEditing, transcriptEditing } = editors;
  const { showDocumentRevisions } = history;
  const { correctionService } = status;
  const { transcriptCorrection } = correction;
  return (
    <div className="review-section-heading">
      <div>
        <span className="section-kicker">
          {reviewSemanticParagraphs.length
            ? `${reviewSemanticParagraphs.length} 个语义段落 · ${transcript.length} 条识别片段`
            : `${transcript.length} 段已保存`}
        </span>
        <h2>完整会议文字</h2>
      </div>
      <div className="document-heading-actions">
        <span className={`document-source document-source--${transcriptEditor.isUserFinal ? "user_final" : transcriptCorrection.state === "corrected" ? "ai_generated" : "raw"}`}>
          {transcriptEditor.isUserFinal
            ? "用户最终稿"
            : transcriptCorrection.state === "corrected"
              ? "AI 修正版"
              : correctionService.state === "disabled" ? "识别文字"
              : transcriptCorrection.state === "processing"
                ? correctionService.state === "unconfigured" ? "识别原文（待配置 AI）" : "AI 校对中"
                : transcriptCorrection.state === "failed"
                  ? transcriptCorrection.verified > 0
                    ? `部分已校对（${transcriptCorrection.verified}/${transcriptCorrection.total}）`
                    : "原始 ASR（校对失败）"
                  : transcriptCorrection.state === "skipped" ? "识别文字（未启用 AI 校对）" : "原始 ASR"}
        </span>
        <button className="icon-button" type="button" onClick={() => void showDocumentRevisions("transcript")} title="完整文字版本历史" aria-label="查看完整文字版本历史">
          <History size={17} />
        </button>
        <button className="icon-button" type="button" onClick={onReloadTranscript} title="重新加载文字" aria-label="重新加载文字">
          <RefreshCw size={17} />
        </button>
        <button className="secondary-button compact-button" type="button" onClick={() => void toggleTranscriptEditing()} disabled={transcriptEditor.saveState === "saving"}>
          {transcriptEditing ? <X size={14} /> : <Pencil size={14} />}
          {transcriptEditing ? "完成编辑" : "编辑最终文字"}
        </button>
      </div>
    </div>
  );
}

function TranscriptEditor({ editors }: Pick<ReviewModel, "editors">) {
  const { transcriptEditor } = editors;
  return (
    <div className="transcript-document-editor">
      <p className="document-save-summary" role="status">
        {transcriptEditor.saveState === "error"
          ? "保存失败，本地草稿已保留"
          : transcriptEditor.saveState === "saving"
            ? "正在自动保存用户最终文字"
            : transcriptEditor.saveState === "unsaved" ? "等待自动保存" : "用户最终文字已保存"}
      </p>
      {transcriptEditor.recoveredLocalDraft ? <p className="inline-warning">已恢复上次未保存的文字草稿。</p> : null}
      {transcriptEditor.draft.map((segment, index) => (
        <label key={segment.segmentId} className="transcript-edit-segment">
          <span>
            {segment.speakerLabel ? `${segment.speakerLabel} · ` : ""}
            {index + 1} · {segment.startedAtMs === null ? "时间未知" : `${Math.floor(segment.startedAtMs / 60_000)}:${String(Math.floor(segment.startedAtMs / 1_000) % 60).padStart(2, "0")}`}
          </span>
          <textarea
            id={segmentDomId(segment.segmentId)}
            value={segment.text}
            onChange={(event) => transcriptEditor.setDraft((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, text: event.target.value } : item))}
            aria-label={`编辑会议文字第 ${index + 1} 段`}
          />
        </label>
      ))}
      {transcriptEditor.error ? (
        <p className="inline-error">{transcriptEditor.error}<button type="button" onClick={() => void transcriptEditor.saveNow()}>重试保存</button></p>
      ) : null}
    </div>
  );
}

export function ReviewTranscriptTab(model: TranscriptProps) {
  const { state, onRenameSpeaker } = model.props;
  const { displayTranscript, reviewSemanticParagraphs, transcriptEditing } = model.editors;
  const { pendingEvidence, seekAudio } = model.navigation;
  return (
    <div className="review-transcript">
      <TranscriptHeading {...model} />
      {state.fullTranscriptError ? <p className="inline-error">{state.fullTranscriptError}</p> : null}
      {transcriptEditing ? <TranscriptEditor editors={model.editors} /> : (
        <TranscriptPane
          segments={displayTranscript}
          evidenceSegmentId={pendingEvidence}
          semanticParagraphs={reviewSemanticParagraphs}
          archivedTranscript=""
          archivedSegmentCount={0}
          activePartial={null}
          connection={state.connection}
          aiIndicator={state.runtime.ai}
          liveMode={false}
          speakers={state.speakers}
          onRenameSpeaker={onRenameSpeaker}
          onSeekAudio={seekAudio}
        />
      )}
      <DocumentHistory history={model.history} kind="transcript" />
    </div>
  );
}
