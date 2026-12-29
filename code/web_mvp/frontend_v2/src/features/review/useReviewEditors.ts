import { useCallback, useMemo, useState } from "react";
import type { MeetingViewState, TranscriptSegment } from "../../domain/events";
import { useReviewDocumentDraft, type DocumentSaveState } from "./useReviewDocumentDraft";
import type { ReviewWorkspaceProps, SaveDocument } from "./reviewTypes";
import {
  displayText,
  type EditableDecision,
  type EditableActionItem,
  type EditableRisk,
  type EditableTranscriptSegment,
  editableDecisions,
  editableActions,
  editableRisks,
  editableTranscript,
  decisionsContent,
  actionsContent,
  risksContent,
  transcriptContent,
} from "./reviewDocumentValues";
import { type MinutesActions, minutesActions, mergeOpenQuestions } from "./minutesActions";
import { hasSeparateSystemAudio } from "./audioLabels";

function useDecisionsDraft(
  state: MeetingViewState, minutesActionData: MinutesActions, factsEditing: boolean, saveDocument: SaveDocument,
) {
  const decisionFallback = useMemo<EditableDecision[]>(() => {
    const realtime = state.decisionCandidates
      .filter((item) => item.status !== "dismissed")
      .map((item) => ({
        id: item.id,
        text: item.text,
        status: item.status,
        evidenceSegmentId: item.evidenceSegmentIds[0] ?? null,
      }));
    return realtime.length
      ? realtime
      : minutesActionData.decisions.map((text, index) => ({
          id: `decision-minutes-${index}`,
          text,
          status: "confirmed",
          evidenceSegmentId: null,
        }));
  }, [minutesActionData.decisions, state.decisionCandidates]);
  const saveDecisions = useCallback(
    (revision: number, content: unknown) => saveDocument("decisions", revision, content),
    [saveDocument],
  );
  return useReviewDocumentDraft({
    meetingId: state.meetingId,
    kind: "decisions",
    document: state.documents?.decisions,
    fallback: decisionFallback,
    enabled: factsEditing,
    fromContent: editableDecisions,
    toContent: decisionsContent,
    onSave: saveDecisions,
  });
}

function useActionsDraft(
  state: MeetingViewState, minutesActionData: MinutesActions, factsEditing: boolean, saveDocument: SaveDocument,
) {
  const actionFallback = useMemo<EditableActionItem[]>(() => {
    const realtime = state.actionItems
      .filter((item) => item.status !== "dismissed")
      .map((item) => ({
        id: item.id,
        text: item.text,
        status: item.status,
        evidenceSegmentId: item.evidenceSegmentIds[0] ?? null,
        owner: item.owner,
        deadline: item.deadline,
      }));
    return realtime.length
      ? realtime
      : minutesActionData.actionItems.map((item, index) => ({
          id: `action-minutes-${index}`,
          text: item.item,
          status: "open",
          evidenceSegmentId: null,
          owner: item.owner,
          deadline: item.deadline,
        }));
  }, [minutesActionData.actionItems, state.actionItems]);
  const saveActions = useCallback(
    (revision: number, content: unknown) => saveDocument("action_items", revision, content),
    [saveDocument],
  );
  return useReviewDocumentDraft({
    meetingId: state.meetingId,
    kind: "action_items",
    document: state.documents?.action_items,
    fallback: actionFallback,
    enabled: factsEditing,
    fromContent: editableActions,
    toContent: actionsContent,
    onSave: saveActions,
  });
}

function useRisksDraft(
  state: MeetingViewState, minutesActionData: MinutesActions, factsEditing: boolean, saveDocument: SaveDocument,
) {
  const riskFallback = useMemo<EditableRisk[]>(() => {
    const realtime = state.risks
      .filter((item) => item.status !== "dismissed")
      .map((item) => ({
        id: item.id,
        text: item.text,
        status: item.status,
        evidenceSegmentId: item.evidenceSegmentIds[0] ?? null,
        mitigation: item.mitigation,
      }));
    return realtime.length
      ? realtime
      : minutesActionData.risks.map((text, index) => ({
          id: `risk-minutes-${index}`,
          text,
          status: "open",
          evidenceSegmentId: null,
          mitigation: null,
        }));
  }, [minutesActionData.risks, state.risks]);
  const saveRisks = useCallback(
    (revision: number, content: unknown) => saveDocument("risks", revision, content),
    [saveDocument],
  );
  return useReviewDocumentDraft({
    meetingId: state.meetingId,
    kind: "risks",
    document: state.documents?.risks,
    fallback: riskFallback,
    enabled: factsEditing,
    fromContent: editableRisks,
    toContent: risksContent,
    onSave: saveRisks,
  });
}

function useTranscriptDraft(state: MeetingViewState, transcript: TranscriptSegment[], saveDocument: SaveDocument) {
  const [transcriptEditing, setTranscriptEditing] = useState(false);
  const transcriptFallback = useMemo<EditableTranscriptSegment[]>(() => transcript.map((segment) => ({
    segmentId: segment.segmentId,
    text: displayText(segment),
    startedAtMs: segment.startedAtMs,
    endedAtMs: segment.endedAtMs,
    speakerId: segment.speakerId ?? null,
    speakerLabel: segment.speakerLabel ?? null,
    speakerConfidence: segment.speakerConfidence ?? null,
  })), [transcript]);
  const saveTranscript = useCallback(
    (revision: number, content: unknown) => saveDocument("transcript", revision, content),
    [saveDocument],
  );
  const transcriptSource = state.documents?.transcript?.source;
  const readTranscriptContent = useCallback((content: unknown, fallback: ReturnType<typeof editableTranscript>) => (
    transcriptSource === "user_final" ? editableTranscript(content, fallback) : fallback
  ), [transcriptSource]);
  const transcriptEditor = useReviewDocumentDraft({
    meetingId: state.meetingId,
    kind: "transcript",
    document: state.documents?.transcript,
    fallback: transcriptFallback,
    enabled: transcriptEditing,
    fromContent: readTranscriptContent,
    toContent: transcriptContent,
    onSave: saveTranscript,
  });

  const toggleTranscriptEditing = async () => {
    if (!transcriptEditing) {
      setTranscriptEditing(true);
      return;
    }
    if (transcriptEditor.saveState === "saving") return;
    const saved = transcriptEditor.saveState === "unsaved" || transcriptEditor.saveState === "error"
      ? await transcriptEditor.saveNow()
      : true;
    if (saved) setTranscriptEditing(false);
  };
  return { transcriptEditor, transcriptEditing, toggleTranscriptEditing };
}

function useTranscriptDisplay(
  state: MeetingViewState, transcript: TranscriptSegment[],
  transcriptEditor: ReturnType<typeof useTranscriptDraft>["transcriptEditor"],
) {
  const transcriptOverrides = useMemo(
    () => new Map(transcriptEditor.draft.map((item) => [item.segmentId, item])),
    [transcriptEditor.draft],
  );
  const separateSystemAudio = useMemo(() => transcript.some((segment) => segment.sourceTrack === "system_audio"),
    [transcript]) || hasSeparateSystemAudio(state);
  const displayTranscript = useMemo(() => transcript.map((segment) => {
    const override = transcriptEditor.isUserFinal ? transcriptOverrides.get(segment.segmentId) : undefined;
    return {
      ...segment,
      sourceTrack: segment.sourceTrack === "microphone" && !separateSystemAudio ? null : segment.sourceTrack,
      normalizedText: override?.text ?? displayText(segment),
      speakerId: override?.speakerId ?? segment.speakerId ?? null,
      speakerLabel: override?.speakerLabel ?? segment.speakerLabel ?? null,
      speakerConfidence: override?.speakerConfidence ?? segment.speakerConfidence ?? null,
    };
  }), [transcript, transcriptOverrides, transcriptEditor.isUserFinal, separateSystemAudio]);
  const reviewSemanticParagraphs = transcriptEditor.isUserFinal ? [] : (state.semanticParagraphs ?? []);
  const reviewBasedOnOldTranscript = Boolean(
    state.documents?.minutes?.dirtyState === "stale" || ((state.documents?.minutes || state.minutes) &&
    (state.documents?.minutes?.updatedAtMs ?? state.minutes?.updatedAtMs ?? 0) < Math.max(
      state.documents?.transcript?.source === "user_final" ? state.documents.transcript.updatedAtMs ?? 0 : 0,
      ...transcript.filter((segment) => segment.correctionStatus === "changed").map((segment) => segment.correctionUpdatedAtMs ?? segment.updatedAtMs ?? 0),
    )),
  );
  return { displayTranscript, reviewSemanticParagraphs, reviewBasedOnOldTranscript };
}

export function useReviewEditors({ state, onSaveDocument }: ReviewWorkspaceProps, transcript: TranscriptSegment[]) {
  const saveDocument = useMemo(
    () => onSaveDocument ?? (async () => {
      throw new Error("当前页面未连接文档保存接口");
    }),
    [onSaveDocument],
  );
  const [minutesSaveState, setMinutesSaveState] = useState<DocumentSaveState>("saved");
  const [factsEditing, setFactsEditing] = useState(false);
  const keptSuggestions = state.suggestions.filter(
    (suggestion) => suggestion.status === "committed" && suggestion.feedback === "kept",
  );
  const pendingQuestions = state.openQuestions.filter((question) =>
    ["open", "carried_over", "unknown"].includes(question.status),
  );
  const minutesActionData = minutesActions(state.minutes?.markdown ?? "", state.minutes?.structured ?? null);
  const reviewQuestions = mergeOpenQuestions(minutesActionData.openQuestions, pendingQuestions);
  const decisionsEditor = useDecisionsDraft(state, minutesActionData, factsEditing, saveDocument);
  const actionsEditor = useActionsDraft(state, minutesActionData, factsEditing, saveDocument);
  const risksEditor = useRisksDraft(state, minutesActionData, factsEditing, saveDocument);
  const transcriptDraft = useTranscriptDraft(state, transcript, saveDocument);
  const display = useTranscriptDisplay(state, transcript, transcriptDraft.transcriptEditor);

  const toggleFactsEditing = async () => {
    if (!factsEditing) {
      setFactsEditing(true);
      return;
    }
    const editors = [decisionsEditor, actionsEditor, risksEditor];
    if (editors.some((editor) => editor.saveState === "saving")) return;
    const results = await Promise.all(editors.map((editor) =>
      editor.saveState === "unsaved" || editor.saveState === "error" ? editor.saveNow() : Promise.resolve(true),
    ));
    if (results.every(Boolean)) setFactsEditing(false);
  };
  const saveStates = {
    minutes: minutesSaveState,
    decisions: decisionsEditor.saveState,
    action_items: actionsEditor.saveState,
    risks: risksEditor.saveState,
    transcript: transcriptDraft.transcriptEditor.saveState,
  };
  return {
    decisionsEditor, actionsEditor, risksEditor, factsEditing, toggleFactsEditing,
    ...transcriptDraft, ...display, keptSuggestions, reviewQuestions, setMinutesSaveState, saveDocument, saveStates,
  };
}
