import { useRef, useState } from "react";

export function useQuickStart() {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [aiReady, onConfigured] = useState<boolean | null>(null);
  const [hasMeeting, onSavedMeeting] = useState<boolean | null>(null);
  return {
    providerProps: { triggerRef, onConfigured },
    onSavedMeeting,
    progress: { aiReady, hasMeeting, onConfigure: () => triggerRef.current?.click() },
  };
}
