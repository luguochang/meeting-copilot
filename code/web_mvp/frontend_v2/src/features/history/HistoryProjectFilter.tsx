import { useEffect, useState } from "react";
import type { KnowledgeApi } from "../../api/knowledge";
import type { MeetingHistoryItem } from "../../domain/events";

interface Props {
  api?: Pick<KnowledgeApi, "listProjects">;
  meetings: MeetingHistoryItem[];
  value: string;
  onChange: (id: string) => void;
}

export function HistoryProjectFilter({ api, meetings, value, onChange }: Props) {
  const [projects, setProjects] = useState<Map<string, string>>(new Map());
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!api?.listProjects) return;
    const controller = new AbortController();
    const { signal } = controller;
    async function readProjects(client: NonNullable<Props["api"]>) {
      const names = new Map<string, string>();
      const seen = new Set<string>();
      let cursor: string | null = null;
      do {
        const page = await client.listProjects(cursor, signal);
        if (signal.aborted) return;
        for (const item of page.items) names.set(item.id, item.name);
        cursor = page.hasMore ? page.nextCursor : null;
        if (cursor && seen.has(cursor)) break;
        if (cursor) seen.add(cursor);
      } while (cursor);
      setProjects(names);
      setFailed(false);
    }
    void readProjects(api).catch(() => { if (!signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [api]);

  const options = new Map(projects);
  for (const { projectId, projectName } of meetings) {
    if (projectId && projectName && !options.has(projectId)) options.set(projectId, projectName);
  }
  if (value && !options.has(value)) options.set(value, "已选项目");
  return (
    <label className="history-filter history-project-filter">
      <span className="sr-only">按项目筛选</span>
      <select value={value} onChange={event => onChange(event.target.value)} title={options.get(value)}>
        <option value="">全部项目</option>
        {[...options].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        {failed && <option disabled>项目列表加载失败，请刷新</option>}
      </select>
    </label>
  );
}

export function ProjectBadge({ name }: { name?: string | null }) {
  return name ? <span className="history-project-badge" title={name}>{name}</span> : null;
}
