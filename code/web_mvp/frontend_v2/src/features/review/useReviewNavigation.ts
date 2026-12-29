import { useCallback, useEffect, useState, type RefObject } from "react";
import { motionAwareScrollBehavior } from "../../app/motion";
import { segmentDomId } from "../live-meeting/domIds";
import type { ReviewTab } from "./reviewTypes";
import type { useReviewEditors } from "./useReviewEditors";

export function useReviewNavigation(
  { transcriptEditing, displayTranscript }: ReturnType<typeof useReviewEditors>,
  audioRef: RefObject<HTMLAudioElement>,
) {
  const [activeTab, setActiveTab] = useState<ReviewTab>("review");
  const [pendingEvidence, setPendingEvidence] = useState<string | null>(null);
  const [evidenceReturnTab, setEvidenceReturnTab] = useState<ReviewTab | null>(null);
  const [pendingAudioOffsetMs, setPendingAudioOffsetMs] = useState<number | null>(null);

  const evidenceAvailable = pendingEvidence !== null && displayTranscript.some((segment) => segment.segmentId === pendingEvidence);
  useEffect(() => {
    if (activeTab !== "transcript" || !pendingEvidence || !evidenceAvailable) return;
    const frame = window.requestAnimationFrame(() => {
      const anchor = document.getElementById(segmentDomId(pendingEvidence));
      const paragraph = anchor?.closest<HTMLElement>(".transcript-segment") ?? anchor;
      paragraph?.scrollIntoView({ behavior: motionAwareScrollBehavior(), block: "center" });
      paragraph?.focus({ preventScroll: true });
      paragraph?.classList.add("is-evidence-target");
    });
    return () => window.cancelAnimationFrame(frame);
  }, [activeTab, pendingEvidence, evidenceAvailable, transcriptEditing]);

  const showEvidence = (segmentId: string) => {
    setEvidenceReturnTab(activeTab);
    setPendingEvidence(segmentId);
    setActiveTab("transcript");
  };

  const seekAudio = (offsetMs: number) => {
    setPendingAudioOffsetMs(Math.max(0, offsetMs));
    setActiveTab("audio");
  };

  const seekPending = useCallback(() => {
    if (pendingAudioOffsetMs === null || !audioRef.current) return;
    audioRef.current.currentTime = pendingAudioOffsetMs / 1_000;
    setPendingAudioOffsetMs(null);
  }, [audioRef, pendingAudioOffsetMs]);

  useEffect(() => {
    if (activeTab === "audio") seekPending();
  }, [activeTab, seekPending]);

  const selectTab = (tab: ReviewTab) => {
    setPendingEvidence(null);
    setEvidenceReturnTab(null);
    setActiveTab(tab);
  };

  const returnToEvidence = () => {
    if (!evidenceReturnTab) return;
    setActiveTab(evidenceReturnTab);
    setEvidenceReturnTab(null);
  };
  return {
    activeTab, setActiveTab, selectTab, pendingEvidence, evidenceReturnTab, returnToEvidence,
    showEvidence, seekAudio, seekPending,
  };
}
