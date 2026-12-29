import { useEffect, useState } from "react";
import { ChevronRight } from "lucide-react";
import { listProjectMeetings, type ProjectMeeting, type ProjectMeetingsPage } from "../../api/knowledgeClosure";

const dateTime = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short" });

function MeetingRow({ meeting, onOpen }: { meeting: ProjectMeeting; onOpen: () => void }) {
  const status = meeting.status === "ended" ? "已结束" : meeting.status === "live" ? "进行中" : "状态待确认";
  return <li>
    <button type="button" className="library-meeting" onClick={onOpen}>
      <span className="library-meeting-info">
        <strong>{meeting.title.trim() || "未命名会议"}</strong>
        <span>{dateTime.format(meeting.created_at_ms)} · {status}</span>
      </span>
      <span className="library-meeting-details">
        {meeting.archived_document_id ? <b>已归档</b> : <span>未归档</span>}
        <span>未完成待办 {meeting.open_action_count}</span>
      </span>
      <ChevronRight size={16} aria-hidden="true" />
    </button>
  </li>;
}

interface Props {
  projectId: string | null;
  onStartMeeting?: () => void;
  onOpenMeeting: (id: string) => void;
}

export function ProjectMeetingsPanel({ projectId, onOpenMeeting, onStartMeeting }: Props) {
  const [page, setPage] = useState<ProjectMeetingsPage>();
  const [cursors, setCursors] = useState<string[]>([]);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState(false);
  const cursor = cursors.at(-1);
  useEffect(() => {
    if (!projectId) return;
    const controller = new AbortController();
    setPage(undefined);
    setError(false);
    void listProjectMeetings(projectId, { cursor, limit: 20 }, controller.signal).then((result) => {
      if (!controller.signal.aborted) setPage(result);
    }).catch(() => {
      if (!controller.signal.aborted) setError(true);
    });
    return () => controller.abort();
  }, [projectId, cursor, retry]);

  return <section className="project-workspace library-meetings" aria-label="关联会议">
    <header><h2>关联会议</h2>
      {onStartMeeting && <button type="button" className="knowledge-primary" onClick={onStartMeeting}>为此项目开始会议</button>}
    </header>
    {!projectId ? <p>请选择一个项目，查看关联会议。</p>
      : error ? <div className="knowledge-alert" role="alert">暂时无法读取关联会议。
        <button type="button" onClick={() => setRetry((n) => n + 1)}>重试</button>
      </div>
      : !page ? <p role="status">正在读取关联会议…</p>
      : !page.items.length ? <p>暂无关联会议。</p>
      : <ul>{page.items.map((meeting) => <MeetingRow key={meeting.meeting_id} meeting={meeting}
          onOpen={() => onOpenMeeting(meeting.meeting_id)} />)}</ul>}
    {(cursors.length > 0 || page?.has_more) && <div className="knowledge-pagination">
      <button type="button" disabled={!cursors.length} onClick={() => setCursors(cursors.slice(0, -1))}>上一页</button>
      <span>第 {cursors.length + 1} 页</span>
      <button type="button" disabled={!page?.has_more || !page.next_cursor}
        onClick={() => page?.next_cursor && setCursors([...cursors, page.next_cursor])}>下一页</button>
    </div>}
  </section>;
}
