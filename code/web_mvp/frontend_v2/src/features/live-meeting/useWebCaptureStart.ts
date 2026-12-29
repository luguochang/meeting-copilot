import { useEffect, useRef, useState } from "react";
import type { WebAudioMode } from "./webAudioMixer";
import { withWebCapture, stopInputs, type WebInputs, type WebCapture } from "./webCapture";

export function useWebCaptureStart(open: boolean) {
  const pending = useRef<AbortController | null>(null);
  const [requesting, setRequesting] = useState(false);
  useEffect(() => {
    const cancel = () => pending.current?.abort();
    window.addEventListener("pagehide", cancel);
    return () => {
      window.removeEventListener("pagehide", cancel);
      cancel();
    };
  }, [open]);

  async function startShared(
    deviceId: string | null, mode: WebAudioMode, prepared: WebInputs | undefined, start: (capture: WebCapture) => Promise<void>,
  ) {
    if (pending.current || !open) {
      if (prepared) stopInputs(prepared);
      return;
    }
    const controller = new AbortController();
    pending.current = controller;
    setRequesting(true);
    try {
      await withWebCapture(deviceId, controller.signal, start, mode, prepared);
    } catch (error) {
      if (!controller.signal.aborted) throw error;
    } finally {
      pending.current = null;
      setRequesting(false);
    }
  }
  return { requesting, startShared };
}
