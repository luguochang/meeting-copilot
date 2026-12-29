import { reconcileCopilot } from "../copilotV2";
import { isLocalReflexCoachProjection, type MeetingSnapshot, type MeetingViewState } from "../events";
import { mergeRecentContextHistory } from "./context";
import { applyCoachSupersession, coachDecisionReplacesPrior, mergeCoachHistory } from "./copilot";
import { mergeFacts } from "./review";
import { endedRuntime } from "./runtime";
import { mergeSuggestions } from "./suggestions";
import { compactSegments, mergeTranscriptSegments } from "./transcript";

export function applySnapshot(state: MeetingViewState, snapshot: MeetingSnapshot, receivedAtMs: number): MeetingViewState {
  if (snapshot.meetingId !== state.meetingId || snapshot.lastSeq < state.lastSeq) return state;
  const snapshotSegments = mergeTranscriptSegments(state.segments, snapshot.segments);
  const snapshotCoachHistory = snapshot.coachHistory ?? [];
  const snapshotRecentContextHistory = snapshot.recentContextHistory ?? [];
  const compacted = compactSegments(snapshotSegments);
  const meetingEnded = state.runtime.phase === "ended" || snapshot.runtime.phase === "ended";
  const mergedCoachHistory = mergeCoachHistory(state.coachHistory, snapshotCoachHistory);
  const snapshotFollowUp = snapshot.followUp?.origin === "local_reflex" &&
    !isLocalReflexCoachProjection(snapshot.followUp)
    ? null
    : snapshot.followUp ?? null;
  const snapshotCoachDecision = snapshot.coachDecision?.origin === "local_reflex" &&
    snapshot.coachDecision.status === "intervention" && !snapshotFollowUp
    ? null
    : snapshot.coachDecision ?? null;
  return {
    ...state,
    ...snapshot,
    copilotV2: reconcileCopilot(state.copilotV2, snapshot.copilotV2, meetingEnded),
    liveAnalysisProfile: snapshot.liveAnalysisProfile ?? "legacy",
    liveAnalysisProfileLocked: snapshot.liveAnalysisProfileLocked,
    semanticParagraphs: snapshot.semanticParagraphs ?? [],
    activeParagraph: snapshot.activeParagraph ?? null,
    ...compacted,
    fullTranscript: state.fullTranscript.length
      ? mergeTranscriptSegments(state.fullTranscript, snapshotSegments)
      : state.fullTranscript,
    suggestions: mergeSuggestions(state.suggestions, snapshot.suggestions),
    decisionCandidates: mergeFacts(state.decisionCandidates, snapshot.decisionCandidates),
    actionItems: mergeFacts(state.actionItems, snapshot.actionItems),
    risks: mergeFacts(state.risks, snapshot.risks),
    followUp: meetingEnded ? null : snapshotFollowUp,
    semanticFollowUp: meetingEnded ? null : snapshot.semanticFollowUp ?? null,
    coachDecision: meetingEnded ? null : snapshotCoachDecision,
    coachHistory: applyCoachSupersession(
      mergedCoachHistory,
      snapshotCoachDecision,
      coachDecisionReplacesPrior(snapshotCoachDecision, Boolean(snapshotFollowUp)),
    ),
    recentContextHistory: mergeRecentContextHistory([], snapshotRecentContextHistory),
    audio: meetingEnded && snapshot.audio.status === "recording"
      ? { ...snapshot.audio, status: "assembling" }
      : snapshot.audio,
    runtime: meetingEnded ? endedRuntime(snapshot.runtime) : snapshot.runtime,
    connection: "live",
    lastSyncedAtMs: receivedAtMs,
    transportError: null,
    ending: snapshot.runtime.phase === "ending",
    endError: null,
  };
}
