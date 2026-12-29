import { useEffect, useRef, useState } from "react";
import type { MeetingApi } from "../../api/client";
import type { CopilotState } from "../../domain/copilotV2";

export type CopilotApi = Pick<MeetingApi, "requestCopilot" | "setCopilotAutomatic" | "createNote">;

function usePendingJob(state: CopilotState) {
  const [waitingFor, setWaitingFor] = useState("");
  useEffect(() => {
    if (!waitingFor) return;
    if (state.latest?.jobId === waitingFor || state.streamingCards?.some((card) => card.jobId === waitingFor)
      || state.cards.some((card) => card.jobId === waitingFor)) setWaitingFor("");
  }, [waitingFor, state.latest, state.streamingCards, state.cards]);

  // This deadline must not restart on each snapshot or concurrent stream.
  useEffect(() => {
    if (!waitingFor) return;
    const timer = window.setTimeout(() => setWaitingFor(""), 30_000);
    return () => window.clearTimeout(timer);
  }, [waitingFor]);
  return [waitingFor, setWaitingFor] as const;
}

export function useCopilotControls(meetingId: string, api: CopilotApi, state: CopilotState) {
  const [automatic, setAutomatic] = useState(state.automatic);
  const [toggling, setToggling] = useState(false);
  const [switchError, setSwitchError] = useState(false);
  const [sending, setSending] = useState("");
  const [waitingFor, setWaitingFor] = usePendingJob(state);
  const [failed, setFailed] = useState(false);
  const attempt = useRef<{ text: string; key: string } | null>(null);
  const [draft, setDraft] = useState("");

  useEffect(() => { setAutomatic(state.automatic); }, [state.automatic]);
  useEffect(() => { setFailed(false); }, [state.latest?.jobId]);

  async function toggle() {
    if (toggling || !api.setCopilotAutomatic) return;
    setSwitchError(false);
    setToggling(true);
    try {
      setAutomatic(await api.setCopilotAutomatic(meetingId, !automatic, AbortSignal.timeout(10_000)));
    } catch {
      setSwitchError(true);
    } finally {
      setToggling(false);
    }
  }

  async function request(raw: string, clearDraft = false) {
    const text = raw.trim();
    if (sending || !api.requestCopilot || !text || Array.from(text).length > 500) return;
    setSending(text);
    setFailed(false);
    // Keep the key across transport retries so a lost 202 never charges for a second turn.
    if (attempt.current?.text !== text) {
      attempt.current = { text, key: crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}` };
    }
    try {
      const id = await api.requestCopilot(meetingId, text, attempt.current.key, AbortSignal.timeout(10_000));
      setWaitingFor(id);
      attempt.current = null;
      if (clearDraft) setDraft((value) => value === raw ? "" : value);
    } catch {
      setFailed(true);
    } finally {
      setSending("");
    }
  }
  return { automatic, toggling, toggle, switchError, sending, waitingFor, failed, request, draft, setDraft };
}
