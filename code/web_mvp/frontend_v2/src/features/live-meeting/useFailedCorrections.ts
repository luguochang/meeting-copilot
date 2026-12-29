import { useEffect, useMemo, useState } from "react";
import type { TranscriptSegment } from "../../domain/events";
import { requestJson } from "../settings/providerSettingsApi";

const skipped = new Set(["correction_disabled_by_setting", "correction_not_evaluated", "not_requested"]);

export function useFailedCorrections(segments: TranscriptSegment[]) {
  const failed = useMemo(() => new Set(segments
    .filter(item => item.correctionStatus === "failed_preserved_original"
      && !skipped.has(item.correctionErrorClass ?? ""))
    .map(item => item.segmentId)), [segments]);
  const [enabled, setEnabled] = useState(false);
  const hasFailure = failed.size > 0;
  useEffect(() => {
    if (!hasFailure) return;
    let request = 0;
    const refresh = () => {
      const id = ++request;
      void requestJson<{ enabled: boolean }>("/settings/llm-correction")
        .then(settings => { if (request === id) setEnabled(settings?.enabled === true); })
        .catch(() => { if (request === id) setEnabled(false); });
    };
    refresh();
    window.addEventListener("talktrace:correction-changed", refresh);
    return () => {
      request++;
      window.removeEventListener("talktrace:correction-changed", refresh);
    };
  }, [hasFailure]);
  return enabled ? failed : undefined;
}
