import { useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { getProjectBriefing } from "../../api/knowledgeClosure";

const tabs = {
  documents: "项目资料",
  meetings: "关联会议",
  project: "决策与待办",
  wiki: "项目 Wiki",
  memories: "术语偏好",
};

export type LibraryView = keyof typeof tabs;

interface Props {
  view: LibraryView;
  onSelect: (view: LibraryView) => void;
  projectId?: string;
  refresh: number;
  hasOutcomes: boolean;
  hasMemory: boolean;
}

export function ProjectNavigation({ view, onSelect, projectId, refresh, hasOutcomes, hasMemory }: Props) {
  const [review, setReview] = useState<{ id: string; count: number }>();
  useEffect(() => {
    if (!projectId) return;
    const controller = new AbortController();
    void getProjectBriefing(projectId, controller.signal).then((briefing) => {
      if (!controller.signal.aborted) setReview({ id: projectId, count: briefing.needs_review_count });
    }).catch(() => {
      // A supplementary briefing must not block the library or leave a stale count.
      if (!controller.signal.aborted) setReview(undefined);
    });
    return () => controller.abort();
  }, [projectId, refresh]);

  const count = review && review.id === projectId ? review.count : 0;
  const visible = (tab: LibraryView) => {
    if (tab === "memories") return hasMemory;
    if (tab === "project" || tab === "wiki") return hasOutcomes;
    return true;
  };
  return <>
    <nav className="knowledge-view-tabs" aria-label="资料库工作视图">
      {(Object.keys(tabs) as LibraryView[]).filter(visible).map((tab) => (
        <button key={tab} type="button" aria-pressed={view === tab} onClick={() => {
          if (view !== tab) onSelect(tab);
        }}>{tabs[tab]}</button>
      ))}
    </nav>
    {count > 0 && <div className="library-review-banner" role="status">
      <AlertTriangle size={16} aria-hidden="true" />
      <span>有 {count} 份归档资料的源会议已更新，建议复核确认</span>
    </div>}
  </>;
}
