import { useCallback, useEffect, useRef, useState } from "react";
import { requestEngine, type EngineAction, type EngineSnapshot } from "../../api/asrEngine";

export function useAsrEngine(enabled: boolean, initial: "prepare" | "status") {
  const [engine, setEngine] = useState<EngineSnapshot | null>(null);
  const [pending, setPending] = useState<EngineAction | null>(null);
  const [actionError, setActionError] = useState("");
  const [unavailable, setUnavailable] = useState(false);
  const current = useRef<AbortController | null>(null);

  const run = useCallback(async (action: EngineAction) => {
    const observing = action === "status";
    if (observing && current.current) return;
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    if (!observing) {
      setPending(action);
      setActionError("");
    }
    try {
      const next = await requestEngine(action, controller.signal);
      if (controller.signal.aborted) return;
      setEngine(next);
      setUnavailable(false);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (observing) setUnavailable(true);
      else setActionError(error instanceof Error ? error.message : "操作失败，请重试。");
    } finally {
      if (current.current === controller) {
        current.current = null;
        setPending(null);
      }
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    setEngine(null);
    setUnavailable(false);
    setActionError("");
    setPending(null);
    void run(initial);
    return () => {
      current.current?.abort();
      current.current = null;
    };
  }, [enabled, initial, run]);

  useEffect(() => {
    if (!enabled) return;
    const timer = window.setInterval(() => void run("status"), engine?.status === "preparing" ? 800 : 3000);
    return () => window.clearInterval(timer);
  }, [enabled, engine?.status, run]);

  const legacyFunasrVisible = enabled && engine?.legacyFunasrVisible === true;
  return { legacyFunasrVisible, engine: enabled ? engine : null, pending, busy: pending !== null, unavailable, actionError, run };
}
