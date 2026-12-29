import { useEffect, useRef } from "react";

// Keep the current route visible until the editor has saved or the user confirms leaving.
export function useGuardedPopstate(protectedDraft: boolean, guard: (proceed: () => void) => void) {
  const latest = useRef(guard);
  latest.current = guard;
  useEffect(() => {
    if (!protectedDraft) return;
    const original = window.location.href;
    const state = window.history.state;
    const onBack = (event: PopStateEvent) => {
      event.stopImmediatePropagation();
      const target = window.location.href;
      const nextState = event.state;
      window.history.replaceState(state, "", original);
      latest.current(() => {
        window.history.replaceState(nextState, "", target);
        window.removeEventListener("popstate", onBack, true);
        window.dispatchEvent(new PopStateEvent("popstate", { state: nextState }));
      });
    };
    window.addEventListener("popstate", onBack, true);
    return () => window.removeEventListener("popstate", onBack, true);
  }, [protectedDraft]);
}
