import type { ReviewWorkspaceProps } from "./reviewTypes";
import { useReviewAudio } from "./useReviewAudio";
import { useReviewEditors } from "./useReviewEditors";
import { useReviewRevisions } from "./useReviewRevisions";
import { useReviewStatus, useReviewCorrection } from "./useReviewStatus";
import { useReviewNavigation } from "./useReviewNavigation";
import { useReviewExport } from "./useReviewExport";

// Keep editor drafts, revision history and playback state mounted across tab changes.
export function useReviewModel(props: ReviewWorkspaceProps) {
  const { state } = props;
  const transcript = state.fullTranscript.length ? state.fullTranscript : state.segments;
  const editors = useReviewEditors(props, transcript);
  const audio = useReviewAudio(props);
  const status = useReviewStatus(props, transcript, editors, audio);
  const correction = useReviewCorrection(props, transcript, status);
  const navigation = useReviewNavigation(editors, audio.audioRef);
  const history = useReviewRevisions(props);
  const menu = useReviewExport(props, editors.saveStates);
  return { props, transcript, editors, audio, status, correction, navigation, history, menu };
}

export type ReviewModel = ReturnType<typeof useReviewModel>;
