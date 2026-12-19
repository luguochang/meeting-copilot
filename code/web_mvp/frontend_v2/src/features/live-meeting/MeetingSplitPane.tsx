import { useRef, useState, type CSSProperties, type ReactNode } from "react";

const STORAGE_KEY = "meeting-copilot-transcript-share";
const DEFAULT_SHARE = 68;
const MIN_SHARE = 50;
const MAX_SHARE = 82;

function readShare() {
  try {
    const value = Number(localStorage.getItem(STORAGE_KEY));
    return value >= MIN_SHARE && value <= MAX_SHARE ? value : DEFAULT_SHARE;
  } catch {
    return DEFAULT_SHARE;
  }
}

export function MeetingSplitPane({
  children,
  aiCollapsed = false,
}: {
  children: ReactNode;
  aiCollapsed?: boolean;
}) {
  const container = useRef<HTMLElement>(null);
  const [share, setShare] = useState(readShare);
  const update = (value: number) => {
    const next = Math.round(Math.max(MIN_SHARE, Math.min(MAX_SHARE, value)));
    setShare(next);
    try { localStorage.setItem(STORAGE_KEY, String(next)); } catch { /* Optional layout preference. */ }
  };
  return (
    <main
      ref={container}
      className={`meeting-grid meeting-split-pane${aiCollapsed ? " is-ai-collapsed" : ""}`}
      style={{ "--transcript-share": `${share}%` } as CSSProperties}
    >
      {children}
      <div
        className="meeting-column-divider"
        role="separator"
        tabIndex={0}
        aria-label="调整文字稿与助手宽度"
        aria-orientation="vertical"
        aria-valuemin={MIN_SHARE}
        aria-valuemax={MAX_SHARE}
        aria-valuenow={share}
        aria-valuetext={`文字稿 ${share}%，AI 助手 ${100 - share}%`}
        onPointerDown={(event) => { event.currentTarget.setPointerCapture(event.pointerId); }}
        onPointerMove={(event) => {
          if (!event.currentTarget.hasPointerCapture(event.pointerId) || !container.current) return;
          const rect = container.current.getBoundingClientRect();
          update((event.clientX - rect.left) / rect.width * 100);
        }}
        onPointerUp={(event) => {
          if (event.currentTarget.hasPointerCapture(event.pointerId)) {
            event.currentTarget.releasePointerCapture(event.pointerId);
          }
        }}
        onDoubleClick={() => update(DEFAULT_SHARE)}
        onKeyDown={(event) => {
          if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
          event.preventDefault();
          update(
            event.key === "Home"
              ? MIN_SHARE
              : event.key === "End"
                ? MAX_SHARE
                : share + (event.key === "ArrowLeft" ? -2 : 2),
          );
        }}
      >
        <span aria-hidden="true" />
      </div>
    </main>
  );
}
