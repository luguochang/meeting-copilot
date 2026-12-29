import { useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { HttpMeetingApi } from "../../api/client";
import type {
  AudioTrackId,
  MeetingAudioDerivedAsset,
  MeetingAudioTrackState,
  MeetingAudioWithTracks,
} from "../../api/schema";
import type { ReviewWorkspaceProps } from "./reviewTypes";
import { audioTrackLabel, hasSeparateSystemAudio } from "./audioLabels";

function useTrackList(audioDetail: MeetingAudioWithTracks | null, createdMixedAsset: MeetingAudioDerivedAsset | null) {
  const audioTrackRows = useMemo(() => {
    const tracks = new Map<AudioTrackId, MeetingAudioTrackState[]>();
    for (const track of audioDetail?.trackStates ?? []) {
      const current = tracks.get(track.trackId) ?? [];
      current.push(track);
      tracks.set(track.trackId, current);
    }
    const expectedTracks = audioDetail?.expectedTracks?.length
      ? audioDetail.expectedTracks
      : (["microphone", "system_audio"] as const);
    return expectedTracks.map((trackId) => {
      const parts = (tracks.get(trackId) ?? []).sort((left, right) => left.epoch - right.epoch);
      return {
        trackId,
        track: parts.length ? parts[parts.length - 1] : null,
        epochCount: parts.length,
        durationMs: parts.reduce((total, part) => total + part.durationMs, 0),
      };
    });
  }, [audioDetail?.expectedTracks, audioDetail?.trackStates]);
  const readyAudioTracks = audioTrackRows
    .map(({ track }) => track)
    .filter((track): track is MeetingAudioTrackState => Boolean(track?.status === "ready" && track.playbackUrl));
  const serverMixedAsset = (audioDetail?.derivedAssets ?? []).find(
    (asset) => asset.kind === "mixed" && asset.status === "ready" && asset.playbackUrl,
  ) ?? null;
  const mixedAsset = createdMixedAsset ?? serverMixedAsset;
  const mixedReady = Boolean(mixedAsset?.status === "ready" && mixedAsset.playbackUrl);
  const bothTracksReady = audioTrackRows.length === 2 && audioTrackRows.every(
    ({ track }) => track?.status === "ready" && Boolean(track.playbackUrl),
  );
  const audioHasTrackData = audioTrackRows.some(({ track }) => track !== null);
  const continuationTrack = audioTrackRows.find(
    ({ trackId, epochCount }) => trackId === "microphone" && epochCount > 1,
  ) ?? audioTrackRows.find(({ epochCount }) => epochCount > 1) ?? null;
  const hasContinuousReplay = Boolean(
    continuationTrack && audioDetail?.assembled && audioDetail.playbackUrl,
  );
  const partialAudioFailure = audioHasTrackData && (
    audioDetail?.overallStatus === "partial_failure"
    || (readyAudioTracks.length > 0 && audioTrackRows.some(({ track }) => (
      track === null || track.status === "failed" || track.status === "interrupted"
    )))
  );
  const completeAudioFailure = audioHasTrackData && (
    audioDetail?.overallStatus === "failed" && readyAudioTracks.length === 0
  );
  return { audioTrackRows, readyAudioTracks, mixedAsset, mixedReady, bothTracksReady, audioHasTrackData,
    continuationTrack, hasContinuousReplay, partialAudioFailure, completeAudioFailure };
}

function usePlaybackSource(
  audioDetail: MeetingAudioWithTracks | null,
  selectedAudioKey: string | null,
  { readyAudioTracks, hasContinuousReplay, mixedAsset, mixedReady }: ReturnType<typeof useTrackList>,
  separateSystemAudio: boolean,
) {
  return useMemo(() => {
    if (selectedAudioKey === "continuous" && hasContinuousReplay && audioDetail?.playbackUrl) {
      return { key: "continuous", label: "会议全程", sourceUrl: audioDetail.playbackUrl };
    }
    const selectedTrack = readyAudioTracks.find((track) => `track:${track.trackId}:${track.epoch}` === selectedAudioKey);
    if (selectedTrack) {
      return {
        key: `track:${selectedTrack.trackId}:${selectedTrack.epoch}`,
        label: audioTrackLabel(selectedTrack.trackId, separateSystemAudio),
        sourceUrl: selectedTrack.playbackUrl,
      };
    }
    if (selectedAudioKey?.startsWith("mixed:") && mixedReady && mixedAsset?.playbackUrl) {
      return { key: selectedAudioKey, label: "混合回放", sourceUrl: mixedAsset.playbackUrl };
    }
    if (hasContinuousReplay && audioDetail?.playbackUrl) {
      return { key: "continuous", label: "会议全程", sourceUrl: audioDetail.playbackUrl };
    }
    const defaultTrack = readyAudioTracks.find((track) => track.trackId === "microphone") ?? readyAudioTracks[0];
    if (defaultTrack) {
      return {
        key: `track:${defaultTrack.trackId}:${defaultTrack.epoch}`,
        label: audioTrackLabel(defaultTrack.trackId, separateSystemAudio),
        sourceUrl: defaultTrack.playbackUrl,
      };
    }
    return audioDetail?.playbackUrl
      ? { key: "legacy", label: "会议录音", sourceUrl: audioDetail.playbackUrl }
      : null;
  }, [
    audioDetail?.playbackUrl,
    hasContinuousReplay,
    mixedAsset?.playbackUrl,
    mixedReady,
    readyAudioTracks,
    selectedAudioKey,
    separateSystemAudio,
  ]);
}

function useAudioSelection() {
  const [selectedAudioKey, setSelectedAudioKey] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  const [playbackError, setPlaybackError] = useState<string | null>(null);
  function playAudioTrack(key: string) {
    // Keep play() within the user's click even when switching mounts a new player.
    flushSync(() => {
      setPlaybackError(null);
      setSelectedAudioKey(key);
    });
    const player = audioRef.current;
    player?.play()?.catch((error: unknown) => {
      if (audioRef.current === player && !(error instanceof DOMException && error.name === "AbortError")) {
        setPlaybackError("未能开始回放，请点击播放器中的播放键重试。");
      }
    });
  }
  return { audioRef, selectedAudioKey, setSelectedAudioKey, playbackError, playAudioTrack };
}

export function useReviewAudio({ state, onCreateMixedAudio }: ReviewWorkspaceProps) {
  const selection = useAudioSelection();
  const { selectedAudioKey, setSelectedAudioKey } = selection;
  const [createdMixedAsset, setCreatedMixedAsset] = useState<MeetingAudioDerivedAsset | null>(null);
  const [creatingMixed, setCreatingMixed] = useState(false);
  const [mixedError, setMixedError] = useState<string | null>(null);
  const [mixedNotice, setMixedNotice] = useState<string | null>(null);
  const createMixedAudio = useMemo(
    () => onCreateMixedAudio ?? ((signal?: AbortSignal) => new HttpMeetingApi().createMixedAudio(state.meetingId, signal)),
    [onCreateMixedAudio, state.meetingId],
  );
  const audioDetail = state.audioDetail as MeetingAudioWithTracks | null;
  const tracks = useTrackList(audioDetail, createdMixedAsset);
  const { bothTracksReady } = tracks;
  const separateSystemAudio = hasSeparateSystemAudio(state);
  const selectedAudio = usePlaybackSource(audioDetail, selectedAudioKey, tracks, separateSystemAudio);

  useEffect(() => {
    if (state.meetingId) {
      setSelectedAudioKey(null);
      setCreatedMixedAsset(null);
      setMixedError(null);
      setMixedNotice(null);
    }
  }, [state.meetingId, setSelectedAudioKey]);

  const createMixedReplay = async () => {
    if (!bothTracksReady || creatingMixed) return;
    setCreatingMixed(true);
    setMixedError(null);
    setMixedNotice(null);
    try {
      const asset = await createMixedAudio();
      setCreatedMixedAsset(asset);
      setMixedNotice("混合回放已生成，原来的两条录音仍然保留。");
    } catch (error) {
      setMixedError(error instanceof Error ? error.message : "混合回放生成失败，请稍后重试。");
    } finally {
      setCreatingMixed(false);
    }
  };

  return { ...tracks, separateSystemAudio, audioDetail, audioRef: selection.audioRef, playbackError: selection.playbackError,
    playAudioTrack: selection.playAudioTrack, selectedAudio, createMixedReplay, creatingMixed, mixedError, mixedNotice };
}
