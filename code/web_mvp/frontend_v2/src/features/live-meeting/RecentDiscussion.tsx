import { ChevronDown, ChevronUp, Clock3 } from "lucide-react";
import { useState, type ComponentProps } from "react";
import type { NowRail } from "./NowRail";

type Props = Pick<ComponentProps<typeof NowRail>,
  "recentContextHistory" | "currentTopic" | "decisionCandidates" | "openQuestions" | "onEvidence">;

function recentContextKindLabel(kind: "topic" | "decision" | "question"): string {
  if (kind === "decision") return "结论";
  if (kind === "question") return "待确认";
  return "主题";
}

function recentContextTime(updatedAtMs: number): string {
  if (!updatedAtMs) return "刚刚";
  return new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(updatedAtMs));
}

function collectContext(props: Props) {
  const historyContext = props.recentContextHistory ?? [];
  const fallbackContext = historyContext.length ? [] : [
    props.currentTopic ? {
      contextId: `topic:${props.currentTopic.id}`,
      kind: "topic" as const,
      title: props.currentTopic.text,
      summary: null,
      updatedAtMs: props.currentTopic.updatedAtMs ?? 0,
      evidenceSegmentIds: props.currentTopic.evidenceSegmentIds,
    } : null,
    ...props.decisionCandidates.filter((item) => item.status === "confirmed").map((item) => ({
      contextId: `decision:${item.id}`,
      kind: "decision" as const,
      title: item.text,
      summary: null,
      updatedAtMs: item.updatedAtMs,
      evidenceSegmentIds: item.evidenceSegmentIds,
    })),
    ...props.openQuestions.filter((item) => ["open", "carried_over", "unknown"].includes(item.status)).map((item) => ({
      contextId: `question:${item.id}`,
      kind: "question" as const,
      title: item.text,
      summary: null,
      updatedAtMs: item.updatedAtMs ?? 0,
      evidenceSegmentIds: item.evidenceSegmentIds,
    })),
  ].filter((item): item is NonNullable<typeof item> => item !== null);
  return [...historyContext, ...fallbackContext]
    .sort((left, right) => right.updatedAtMs - left.updatedAtMs)
    .slice(0, 10);
}

export function RecentDiscussion(props: Props) {
  const [recentContextOpen, setRecentContextOpen] = useState(false);
  const [recentContextExpanded, setRecentContextExpanded] = useState(false);
  const recentContextItems = collectContext(props);
  if (!recentContextItems.length) return null;
  const visibleRecentContext = recentContextExpanded ? recentContextItems : recentContextItems.slice(0, 5);
  return (
    <section className="recent-context-strip" aria-label="刚刚讨论">
      <button type="button" onClick={() => setRecentContextOpen((current) => !current)} aria-expanded={recentContextOpen}>
        <span><Clock3 size={14} />刚刚讨论</span>
        {recentContextOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
      </button>
      {recentContextOpen ? (
        <div>
            <ol className="recent-context-timeline" aria-label="最近讨论时间线">
              {visibleRecentContext.map((item) => {
                const evidenceId = item.evidenceSegmentIds[0];
                return (
                  <li key={item.contextId} data-kind={item.kind}>
                    <button type="button" disabled={!evidenceId} onClick={() => evidenceId && props.onEvidence(evidenceId)}>
                      <span className="recent-context-kind">{recentContextKindLabel(item.kind)}</span>
                      <span className="recent-context-copy">
                        <strong>{item.title}</strong>
                        {item.summary && item.summary !== item.title ? <small>{item.summary}</small> : null}
                      </span>
                      <time dateTime={item.updatedAtMs ? new Date(item.updatedAtMs).toISOString() : undefined}>{recentContextTime(item.updatedAtMs)}</time>
                    </button>
                  </li>
                );
              })}
            </ol>
          {recentContextItems.length > 5 ? (
            <button
              className="recent-context-more"
              type="button"
              onClick={() => setRecentContextExpanded((current) => !current)}
              aria-expanded={recentContextExpanded}
            >
              {recentContextExpanded ? <><ChevronUp size={13} />收起</> : <><ChevronDown size={13} />查看更早的 {recentContextItems.length - 5} 条</>}
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
