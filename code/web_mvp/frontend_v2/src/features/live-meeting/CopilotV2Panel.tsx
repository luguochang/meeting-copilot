import { ArrowUp, AudioLines, CircleAlert, History, Search } from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";
import type { CopilotCard, CopilotRun, CopilotState } from "../../domain/copilotV2";
import type { MeetingNote } from "../../domain/events";
import { CopilotV2Card } from "./CopilotV2Card";
import { useCopilotControls, type CopilotApi } from "./useCopilotControls";

const shortcuts = ["我刚错过了什么", "我可以问什么", "帮我组织回应", "解释刚说的内容"];
type Controls = ReturnType<typeof useCopilotControls>;

interface Props {
  meetingId: string;
  api: CopilotApi;
  state: CopilotState;
  captureInactive?: boolean;
  notes: MeetingNote[];
  onSaved(note: MeetingNote): void;
  onEvidence(segmentId: string): void;
  onFollowUp?(card: CopilotCard): void;
}

function statusText(run: CopilotRun | null) {
  switch (run?.status) {
    case "looking_up_knowledge": return "正在查项目资料…";
    case "delivered": return run.latencyMs === null ? "建议已送达" : `最近建议耗时 ${(run.latencyMs / 1000).toFixed(1)}s`;
    case "quiet": return run.quietReason ? `本轮未打断 · ${run.quietReason}` : "本轮未打断";
    case "error": return run.error || "AI 未配置或连接异常，请检查设置";
    default: return run?.manual ? "正在整理建议…" : "副驾聆听中";
  }
}

function currentStatus(state: CopilotState, controls: Controls, captureInactive = false) {
  if (controls.switchError) return { status: "error", label: "切换失败，请重试" };
  if (controls.failed) return { status: "error", label: "请求未发送成功，请重试" };
  if (state.streamingCards?.length) return { status: "generating", label: "正在生成…" };
  if (controls.sending || controls.waitingFor) return { status: "sending", label: "正在整理建议…" };
  const run = state.latest;
  if (!controls.automatic && !run?.manual && run?.status !== "error") {
    return { status: "paused", label: "自动建议已关闭" };
  }
  if (captureInactive && (!run || (run.status === "listening" && !run.manual))) {
    return { status: "paused", label: "等待收音，可手动提问" };
  }
  return { status: run?.status ?? "listening", label: statusText(run), run };
}

function CommandBar({ state, api, controls, captureInactive }: Pick<Props, "state" | "api" | "captureInactive"> & {
  controls: Controls;
}) {
  const { status, label, run } = currentStatus(state, controls, captureInactive);
  const Icon = status === "error" ? CircleAlert : status === "looking_up_knowledge" ? Search : AudioLines;
  const details = run && run.error !== "AI 尚未配置" ? [
    run.toolCalls !== null ? `工具 ${run.toolCalls} 次` : "",
    run.tokens !== null ? `${run.tokens} tokens` : "",
  ].filter(Boolean).join(" · ") : "";
  return <div className="copilot-v2__controls">
    <div className="copilot-v2__status" data-status={status}>
      <span role="status" aria-atomic="true" title={details}><Icon size={15} aria-hidden="true" />{label}</span>
      <button className="copilot-v2__toggle" type="button" role="switch" aria-label="自动建议"
        aria-checked={controls.automatic} disabled={!api.setCopilotAutomatic || controls.toggling}
        onClick={() => void controls.toggle()}>自动建议<span aria-hidden="true" /></button>
    </div>
    <div className="copilot-v2__shortcuts" role="group" aria-label="请求副驾建议">
      {shortcuts.map((prompt) => <button type="button" key={prompt} aria-busy={controls.sending === prompt}
        disabled={!api.requestCopilot || Boolean(controls.sending)}
        onClick={() => void controls.request(prompt)}>{prompt}</button>)}
    </div>
  </div>;
}

function Composer({ controls, api }: { controls: Controls; api: CopilotApi }) {
  return <form className="copilot-v2__composer" onSubmit={(event) => {
    event.preventDefault();
    void controls.request(controls.draft, true);
  }}>
    <input aria-label="直接问副驾" value={controls.draft} maxLength={500}
      placeholder="直接问副驾，如：解释刚才说的技术概念…"
      onKeyDown={(event) => {
        if (event.key === "Enter" && event.nativeEvent.isComposing) event.preventDefault();
      }}
      onChange={(event) => controls.setDraft(event.target.value)} />
    <button type="submit" aria-label="发送给副驾"
      disabled={!api.requestCopilot || !controls.draft.trim() || Boolean(controls.sending)}>
      <ArrowUp size={17} aria-hidden="true" />
    </button>
  </form>;
}

function Feed({ state, meetingId, api, notes, onSaved, onEvidence, onFollowUp }: Props) {
  const [showHistory, setShowHistory] = useState(false);
  const feed = useRef<HTMLDivElement>(null);
  const { cards, streamingCards = [] } = state;
  const first = streamingCards[0] ?? cards[0];
  useLayoutEffect(() => {
    if (feed.current) feed.current.scrollTop = 0;
  }, [first?.jobId]);

  const renderCard = (card: CopilotCard) => (
    <CopilotV2Card key={card.jobId || card.id} card={card} api={api} meetingId={meetingId}
      streaming={streamingCards.includes(card)} onFollowUp={onFollowUp}
      notes={notes} onSaved={onSaved} onEvidence={onEvidence} />
  );
  return <div ref={feed} className="copilot-v2__feed">
    {!first && <p className="copilot-v2__empty">遇到专业概念或问题时，副驾会在这里给出建议。</p>}
    {[...streamingCards, ...cards.slice(0, 3)].map(renderCard)}
    {cards.length > 3 && <>
      <button type="button" className="copilot-v2__history" aria-expanded={showHistory}
        onClick={() => setShowHistory(!showHistory)}>
        <History size={14} aria-hidden="true" />{showHistory ? "收起更早建议" : "查看更早建议"}（{cards.length - 3}）
      </button>
      {showHistory && cards.slice(3).map(renderCard)}
    </>}
  </div>;
}

export function CopilotV2Panel(props: Props) {
  const { state, meetingId, api } = props;
  const controls = useCopilotControls(meetingId, api, state);
  return <section className="copilot-v2" aria-label="实时副驾">
    {state.enabled ? <CommandBar state={state} controls={controls} api={api} captureInactive={props.captureInactive} />
      : <p className="copilot-v2__reference">实时副驾已关闭，仍可查看本场历史建议。</p>}
    <Feed {...props} />
    {state.enabled && <Composer controls={controls} api={api} />}
  </section>;
}
