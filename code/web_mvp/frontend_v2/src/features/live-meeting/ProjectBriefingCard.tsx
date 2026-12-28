import { useEffect, useState } from "react";
import { getProjectBriefing, listProjectMeetings, type ProjectBriefing } from "../../api/knowledgeClosure";

interface Props {
  projectId: string;
  currentMeetingId?: string;
}

type LastMeeting = Pick<NonNullable<ProjectBriefing["latest_meeting"]>, "title" | "summary_text">;

async function previousMeeting(brief: ProjectBriefing, current: string | undefined, signal: AbortSignal) {
  const latest = brief.latest_meeting;
  if (!latest || latest.meeting_id !== current) return latest;
  if (brief.meeting_count <= 1) return null;

  // The live meeting already appears at the top of the project's history.
  const page = await listProjectMeetings(brief.project.id, { limit: 2, signal });
  const prior = page.items.find((item) => item.meeting_id !== current);
  if (!prior) return null;
  const archived = brief.key_documents.find((doc) => doc.source_meeting_id === prior.meeting_id);
  return { title: prior.title, summary_text: archived?.summary_text ?? null };
}

function BriefingDetails({ brief, previous }: { brief: ProjectBriefing; previous: LastMeeting | null }) {
  const tasks = brief.open_action_items.slice(0, 3);
  const summary = previous?.summary_text;
  const source = brief.key_documents.find(doc => doc.summary_text === summary);
  const prefix = source?.title && source.title.trim().replace(/\s+/g, " ") + "。";
  const preview = prefix && summary?.startsWith(prefix) ? summary.slice(prefix.length) : summary;
  return <>
    <div className="briefing-last-meeting">
      <strong>{previous ? `上次会议 · ${previous.title}` : "暂无上次会议记录"}</strong>
      {previous && <p>{preview || "上次会议暂无可用摘要"}</p>}
    </div>
    {tasks.length ? <div>
      <strong>未完成待办{brief.open_action_items.length > tasks.length && " · 前 3 条"}</strong>
      <ul>{tasks.map((task) => <li key={task.id}>
        <span>{task.text}</span>
        <small>{task.owner || "负责人待定"} · {task.deadline || task.due ? `截止 ${task.deadline || task.due}` : "截止时间待定"}</small>
      </li>)}</ul>
    </div> : <span>暂无未完成待办</span>}
    <div className="briefing-counts">
      <span>已确认核心资料 {brief.key_documents.length} 份{brief.key_documents.length === 8 && brief.document_count > 8 ? "（仅列最近 8 份）" : ""}</span>
      {brief.needs_review_count > 0 && <span>另有 {brief.needs_review_count} 份待复核</span>}
    </div>
    <small>本场问答仍按所选资料范围取用。</small>
  </>;
}

function BriefingContent({ projectId, currentMeetingId }: Props) {
  const [data, setData] = useState<{ brief: ProjectBriefing; previous: LastMeeting | null }>();
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void getProjectBriefing(projectId, signal).then(async (brief) => {
      if (signal.aborted) return;
      const previous = await previousMeeting(brief, currentMeetingId, signal);
      if (!signal.aborted) setData({ brief, previous });
    }).catch(() => { if (!signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [attempt, currentMeetingId, projectId]);

  if (failed) return <div role="status">
    暂时无法读取项目简报，不影响录音。
    <button type="button" onClick={() => { setFailed(false); setAttempt((n) => n + 1); }}>重新加载</button>
  </div>;
  if (!data) return <span role="status">正在读取项目简报…</span>;
  return <BriefingDetails {...data} />;
}

export function ProjectBriefingCard(props: Props) {
  return <section className="project-briefing-card" aria-label="项目背景与上次遗留">
    <h4>项目背景与上次遗留</h4>
    <BriefingContent key={JSON.stringify([props.projectId, props.currentMeetingId])} {...props} />
  </section>;
}
