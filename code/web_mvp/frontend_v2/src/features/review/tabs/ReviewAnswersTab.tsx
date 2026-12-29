import { useCallback } from "react";
import { HttpMeetingApi } from "../../../api/client";
import { NowRail } from "../../live-meeting/NowRail";
import { ReviewAskHistory } from "../ReviewAskHistory";
import type { ReviewModel } from "../useReviewModel";

export function ReviewAnswersTab({ props, navigation, menu }: Pick<ReviewModel, "props" | "navigation" | "menu">) {
  const { api, state, knowledgeApi, onKnowledgeSource } = props;
  const { showEvidence } = navigation;
  const { setExportNotice } = menu;
  const readCoachRequestStatus = useCallback((jobId: string, signal?: AbortSignal) => (
    api?.getCoachRequestStatus?.(state.meetingId, jobId, signal) ?? new HttpMeetingApi().getCoachRequestStatus(state.meetingId, jobId, signal)
  ), [api, state.meetingId]);
  return (
    <>
      {(api?.getAskThreads || state.copilotV2?.cards.length) ? (
        <ReviewAskHistory key={`ask:${state.meetingId}`} api={api ?? {}} meetingId={state.meetingId}
          cards={state.copilotV2?.cards} knowledgeApi={knowledgeApi} onEvidence={showEvidence} onKnowledgeSource={onKnowledgeSource} />
      ) : null}
      {((!api?.getAskThreads && !state.copilotV2?.cards.length) || state.coachHistory.length > 0 || state.suggestions.length > 0) ? (
        <NowRail
          key={state.meetingId}
          knowledgeApi={knowledgeApi}
          sourceMeetingId={state.meetingId}
          onKnowledgeSource={onKnowledgeSource}
          viewStateKey={state.meetingId}
          onCoachRequestStatus={readCoachRequestStatus}
          historyOnly
          currentTopic={null}
          followUp={null}
          coachHistory={state.coachHistory}
          suggestions={state.suggestions}
          openQuestions={[]}
          decisionCandidates={[]}
          actionItems={[]}
          risks={[]}
          onEvidence={showEvidence}
          onFeedback={async () => undefined}
          onFactStatus={async () => undefined}
          onMessage={(text) => setExportNotice({ text, error: false })}
        />
      ) : null}
    </>
  );
}
