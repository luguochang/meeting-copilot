import { applyCopilotStatus } from "../copilotV2";
import {
  isFormalLlmFirstPayload,
  isHostCoachInvalidationPayload,
  isLocalReflexCoachPayload,
  type MeetingEvent,
  type MeetingViewState,
} from "../events";
import { applyFact, applyQuestion, applyTopic } from "./context";
import { applyIntelligence } from "./copilot";
import { asRecord } from "./fields";
import { applyApproach, applyIndex, applyMinutes, invalidateReview } from "./review";
import { applyAssembly, applyChunk, applyEnd, applyFailure, applyReady } from "./runtime";
import { applyFeedback, applySuggestion } from "./suggestions";
import { applyPartial, applyRevision, applySegment } from "./transcript";

export function applyEvent(state: MeetingViewState, event: MeetingEvent): MeetingViewState {
  if (event.seq <= state.lastSeq || event.meetingId !== state.meetingId) return state;
  const next: MeetingViewState = { ...state, lastSeq: event.seq };
  if (event.type === "copilot_v2.status" && state.copilotV2) {
    return { ...next, copilotV2: applyCopilotStatus(state.copilotV2, event.payload) };
  }

  const formalAiEvent = event.type === "meeting.topic.updated" || event.type === "meeting.open_question.updated" ||
    event.type === "meeting.intelligence.applied" || event.type === "meeting.decision.updated" ||
    event.type === "meeting.action_item.updated" || event.type === "meeting.risk.updated" ||
    event.type === "suggestion.draft.started" || event.type === "suggestion.draft.delta" ||
    event.type === "suggestion.committed" || event.type === "suggestion.rejected" || event.type === "suggestion.superseded" ||
    event.type === "suggestion.evidence.remapped";
  const suggestionPayload = asRecord(event.payload.suggestion) ?? event.payload;
  const answerSuggestionEvent = formalAiEvent && suggestionPayload.kind === "answer";
  const localReflexEvent = event.type === "meeting.intelligence.applied" &&
    isLocalReflexCoachPayload(event.payload);
  const hostInvalidationEvent = event.type === "meeting.intelligence.applied" && isHostCoachInvalidationPayload(event.payload);
  if (formalAiEvent && !isFormalLlmFirstPayload(event.payload) && !localReflexEvent && !hostInvalidationEvent && !answerSuggestionEvent) return next;
  return dispatchEvent(next, event);
}

function dispatchEvent(next: MeetingViewState, event: MeetingEvent): MeetingViewState {
  switch (event.type) {
    case "transcript.segment.finalized":
    case "transcript.segment.corrected":
    case "transcript.segment.revised":
      return applySegment(next, event);
    case "transcript.segment.speaker_revised":
      return applyRevision(next, event);
    case "suggestion.draft.started":
    case "suggestion.draft.delta":
    case "suggestion.committed":
    case "suggestion.rejected":
    case "suggestion.superseded":
    case "suggestion.evidence.remapped":
      return applySuggestion(next, event);
    case "transcript.segment.partial":
      return applyPartial(next, event);
    case "meeting.topic.updated":
      return applyTopic(next, event);
    case "meeting.open_question.updated":
      return applyQuestion(next, event);
    case "meeting.intelligence.applied":
      return applyIntelligence(next, event);
    case "meeting.decision.updated":
    case "meeting.action_item.updated":
    case "meeting.risk.updated":
      return applyFact(next, event);
    case "meeting.ended":
      return applyEnd(next);
    case "review_document.source.changed":
      return invalidateReview(next, event);
    case "meeting.minutes.ready":
      return applyMinutes(next, event);
    case "meeting.approach.ready":
      return applyApproach(next, event);
    case "meeting.index.ready":
      return applyIndex(next, event);
    case "recording.chunk.committed":
      return applyChunk(next, event);
    case "recording.sealed":
    case "recording.interrupted":
    case "recording.export.queued":
      return applyAssembly(next);
    case "recording.export.ready":
      return applyReady(next);
    case "recording.failed":
      return applyFailure(next);
    case "suggestion.feedback.updated":
      return applyFeedback(next, event);
    default:
      return next;
  }
}
