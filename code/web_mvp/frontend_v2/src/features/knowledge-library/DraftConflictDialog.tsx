import type { KeyboardEvent } from "react";
import "./knowledgeLibrary.css";

interface DraftConflictProps {
  title: string;
  local: string;
  latest: string;
  saveLabel: string;
  onUseLatest: () => void;
  onKeepLocal: () => void;
  onCancel: () => void;
}

export function DraftConflictDialog({
  title, local, latest, saveLabel, onUseLatest, onKeepLocal, onCancel,
}: DraftConflictProps) {
  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (event.key === "Escape") onCancel();
    if (event.key !== "Tab") return;
    const controls = event.currentTarget.querySelectorAll<HTMLElement>("textarea, button");
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (event.shiftKey && event.target === first) { event.preventDefault(); last.focus(); }
    if (!event.shiftKey && event.target === last) { event.preventDefault(); first.focus(); }
  }

  return <div className="knowledge-modal-backdrop">
    <section role="dialog" aria-modal="true" aria-label={title} className="knowledge-modal" onKeyDown={onKeyDown}>
      <h2>{title}</h2>
      <p className="knowledge-muted">其他页面已保存更新，写入已暂停。采用最新版本会放弃本页修改。</p>
      <label>本页修改<textarea rows={5} autoFocus readOnly value={local} /></label>
      <label>最新版本<textarea rows={5} readOnly value={latest} /></label>
      <div className="knowledge-actions">
        <button type="button" onClick={onCancel}>返回编辑</button>
        <button type="button" onClick={onUseLatest}>采用最新版本</button>
        <button type="button" className="knowledge-primary" onClick={onKeepLocal}>{saveLabel}</button>
      </div>
    </section>
  </div>;
}
