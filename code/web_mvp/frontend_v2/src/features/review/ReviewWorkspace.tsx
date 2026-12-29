import { FileAudio, FileText, History, ListChecks, Sparkles } from "lucide-react";
import { useState } from "react";
import type { ReviewTab, ReviewWorkspaceProps } from "./reviewTypes";
import { displayText } from "./reviewDocumentValues";
import { useReviewModel, type ReviewModel } from "./useReviewModel";
import { ReviewMinutesTab } from "./tabs/ReviewMinutesTab";
import { ReviewTranscriptTab } from "./tabs/ReviewTranscriptTab";
import { ReviewAnswersTab } from "./tabs/ReviewAnswersTab";
import { ReviewArchiveArea } from "./ReviewArchiveArea";
import { ReviewExportMenu } from "./ReviewExportMenu";
import { ReviewActionsTab } from "./tabs/ReviewActionsTab";
import { ReviewAudioTab } from "./tabs/ReviewAudioTab";
import { ReviewStatusHeader } from "./ReviewStatusHeader";
import "./reviewClean.css";

const tabs: Array<{ id: ReviewTab; label: string; icon: typeof Sparkles }> = [
  { id: "review", label: "复盘", icon: Sparkles },
  { id: "actions", label: "决策与待办", icon: ListChecks },
  { id: "answers", label: "会中建议与问答", icon: History },
  { id: "transcript", label: "会议文字", icon: FileText },
  { id: "audio", label: "录音", icon: FileAudio },
];

function ReviewTabs({ navigation, menu, props, onArchive }: Pick<ReviewModel, "navigation" | "menu" | "props"> & {
  onArchive: () => void;
}) {
  const { activeTab, selectTab } = navigation;
  return (
    <div className="review-tab-row">
      <div className="review-tabs" role="tablist" aria-label="会后内容">
        {tabs.map((tab) => {
          const Icon = tab.icon;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.id}
              className={activeTab === tab.id ? "is-active" : ""}
              onClick={() => selectTab(tab.id)}
            >
              <Icon size={16} />
              {tab.label}
            </button>
          );
        })}
      </div>
      <ReviewExportMenu menu={menu} onArchive={props.knowledgeApi ? onArchive : undefined} />
    </div>
  );
}

function ReviewPanel({ model }: { model: ReviewModel }) {
  const { activeTab, evidenceReturnTab, returnToEvidence } = model.navigation;
  return (
    <section
      className={`review-tab-panel${activeTab === "transcript" ? " review-tab-panel--transcript" : ""}`}
      role="tabpanel"
    >
      {activeTab === "transcript" && evidenceReturnTab ? (
        <button className="evidence-return-button" type="button" onClick={returnToEvidence}>
          返回{tabs.find((tab) => tab.id === evidenceReturnTab)?.label}
        </button>
      ) : null}
      {activeTab === "answers" && <ReviewAnswersTab {...model} />}
      {activeTab === "review" && <ReviewMinutesTab {...model} />}
      {activeTab === "actions" && <ReviewActionsTab {...model} />}
      {activeTab === "transcript" && <ReviewTranscriptTab {...model} />}
      {activeTab === "audio" && <ReviewAudioTab {...model} />}
    </section>
  );
}

export function ReviewWorkspace(props: ReviewWorkspaceProps) {
  const {
    state, knowledgeApi, projectApi, reconcileApi, onRefresh,
    onOpenProject, onOpenKnowledgeDocument, onOpenProjectProposals,
  } = props;
  const model = useReviewModel(props);
  const { transcript, editors } = model;
  const { exportNotice } = model.menu;
  const [archiveMeeting, setArchiveMeeting] = useState<string | null>(null);

  return (
    <main className="review-workspace">
      <ReviewStatusHeader {...model} />
      <ReviewTabs {...model} onArchive={() => setArchiveMeeting(state.meetingId)} />
      {exportNotice ? (
        <div className={`toast ${exportNotice.error ? "toast--error" : ""}`} role="status">
          {exportNotice.text}
        </div>
      ) : null}

      {knowledgeApi && (
        <ReviewArchiveArea key={`project:${state.meetingId}`} open={archiveMeeting === state.meetingId} onClose={() => setArchiveMeeting(null)}
          knowledgeApi={knowledgeApi} projectApi={projectApi} reconcileApi={reconcileApi}
          meetingId={state.meetingId} documents={state.documents ?? {}} onRefresh={onRefresh} onOpenProject={onOpenProject}
          saveStates={editors.saveStates}
          onOpenDocument={onOpenKnowledgeDocument} onOpenProposals={onOpenProjectProposals} />
      )}
      <ReviewPanel model={model} />
      <span className="sr-live" aria-live="polite">
        {transcript.map(displayText).length ? "会议复盘已加载" : "没有可复盘的会议文字"}
      </span>
    </main>
  );
}
