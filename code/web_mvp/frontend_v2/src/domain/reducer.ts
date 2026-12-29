import { appendCopilotDelta, interruptCopilot } from "./copilotV2";
import { type MeetingAction, type MeetingViewState } from "./events";
import { applyEvent } from "./reducers/events";
import { updateFactStatus } from "./reducers/review";
import { applyMediaAction, createInitialMeetingState } from "./reducers/runtime";
import { applySnapshot } from "./reducers/snapshot";

export { createInitialMeetingState, createSnapshotForTest } from "./reducers/runtime";

export function meetingReducer(state: MeetingViewState, action: MeetingAction): MeetingViewState {
  switch (action.type) {
    case "meeting.bound":
      return action.meetingId === state.meetingId
        ? state
        : createInitialMeetingState(action.meetingId);
    case "snapshot.received":
      return applySnapshot(state, action.snapshot, action.receivedAtMs);
    case "copilot.delta": {
      if (state.meetingId !== action.meetingId || !state.copilotV2 || state.runtime.phase === "ended") return state;
      const copilotV2 = appendCopilotDelta(state.copilotV2, action.chunk);
      return copilotV2 === state.copilotV2 ? state : { ...state, copilotV2 };
    }
    case "events.received": {
      const next = [...action.events]
        .sort((a, b) => a.seq - b.seq)
        .reduce(applyEvent, state);
      return { ...next, lastSyncedAtMs: action.receivedAtMs, transportError: null };
    }
    case "connection.changed":
      return {
        ...state,
        connection: action.connection,
        copilotV2: action.connection === "reconnecting" || action.connection === "offline"
          ? interruptCopilot(state.copilotV2) : state.copilotV2,
        transportError: action.error === undefined ? state.transportError : action.error,
      };
    case "meeting.ending":
      return {
        ...state,
        ending: true,
        endError: null,
        runtime: { ...state.runtime, phase: "ending" },
      };
    case "meeting.end_failed":
      return { ...state, ending: false, endError: action.error };
    case "suggestion.feedback_saved":
      return {
        ...state,
        suggestions: state.suggestions.map((item) =>
          item.suggestionId === action.suggestionId ? { ...item, feedback: action.feedback } : item,
        ),
      };
    case "fact.status_saved":
      return updateFactStatus(state, action.factType, action.factId, action.status);
    default:
      return applyMediaAction(state, action);
  }
}
