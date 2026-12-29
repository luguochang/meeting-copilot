import { FolderOpen } from "lucide-react";
import type { KnowledgeApi } from "../../api/knowledge";
import { KnowledgeScopePicker } from "../knowledge-library/KnowledgeScopePicker";
import { ProjectBriefingCard } from "./ProjectBriefingCard";
import type { usePreflightKnowledge } from "./usePreflightKnowledge";

interface Props {
  api: KnowledgeApi;
  scope: NonNullable<ReturnType<typeof usePreflightKnowledge>>;
  disabled: boolean;
  onSave(): void;
  onEdit(): void;
}

export function MeetingMaterialsProject({ api, scope, disabled, onSave, onEdit }: Props) {
  const { selection, meetingId, dirty, ready, error } = scope;
  return <section className="drawer-project" aria-label="会议资料设置">
    <div className="launch-label"><FolderOpen size={16} />关联项目</div>
    {ready && <KnowledgeScopePicker compact api={api} value={selection}
      onChange={value => { scope.change(value); onEdit(); }} disabled={disabled} />}
    {error ? <p className="inline-error" role="alert">{error}
      <button type="button" disabled={disabled} onClick={() => { scope.retry(); onEdit(); }}>重新读取已保存范围</button>
    </p> : !ready && <p role="status">正在读取会议资料范围…</p>}
    {dirty && !error && <div className="drawer-scope-actions">
      <button disabled={disabled} className="primary-button" type="button" onClick={onSave}>保存资料范围</button>
      <button disabled={disabled} className="secondary-button" type="button"
        onClick={() => { scope.retry(); onEdit(); }}>取消更改</button>
    </div>}
    {ready && selection.projectId && !selection.folderId && selection.documentIds === null &&
      <ProjectBriefingCard projectId={selection.projectId} currentMeetingId={meetingId} />}
  </section>;
}
