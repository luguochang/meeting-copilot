import type { KnowledgeApi } from "../../api/knowledge";
import type { ProjectOutcomesApi } from "../../api/projectOutcomes";
import { isTranscriptEvidence } from "../../api/sourceEvidence";
import { RecentDiscussion } from "./RecentDiscussion";
import { LoaderCircle, MessageSquareText, Plus, Send, Sparkles } from "lucide-react";
import { AskMessage } from "./AskMessage";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ComponentProps, type KeyboardEvent as ReactKeyboardEvent } from "react";
import ReactMarkdown from "react-markdown";
import type { MeetingApi } from "../../api/client";
import type { AskAiMessage, AskAiScope, AskAiThread, MeetingChapter, MeetingNote, MeetingPreparationSnapshot } from "../../domain/events";
import type { CopilotCard, CopilotState } from "../../domain/copilotV2";
import "../../styles/meetingInteraction.css";
import { CopilotV2Panel } from "./CopilotV2Panel";
import { NowRail } from "./NowRail";
import { MeetingFactsPanel } from "./MeetingFactsPanel";
import type { TranscriptSelection, TranscriptSelectionAction } from "./TranscriptPane";

interface AiWorkspaceProps extends ComponentProps<typeof NowRail> {
  copilotV2?: CopilotState;
  captureInactive?: boolean;
  projectApi?: ProjectOutcomesApi;
  meetingId: string;
  api: MeetingApi;
  selection: TranscriptSelection | null;
  askSelectionNonce: number;
  selectionAction?: TranscriptSelectionAction;
  preparationRefreshKey?: number;
  knowledgeApi?: KnowledgeApi;
  onEntitiesChanged?: () => void;
}

const SCOPE_LABELS: Record<AskAiScope, string> = {
  selection: "选中文字",
  recent: "最近内容",
  chapter: "当前章节",
  meeting: "整场会议",
  project: "本场资料（无需会议文字）",
};

const SELECTION_ACTION_PROMPTS: Partial<Record<TranscriptSelectionAction, string>> = {
  explain: "请用通俗清晰的分点方式解释这段内容的核心含义、涉及的专业概念和上下文影响。可结合通用背景知识讲透，并区分本场原话与背景补充。",
  extract_action_items: "请从选中内容提炼行动项，列出事项、负责人和截止时间；原文未说明的字段标记为待确认。",
  mark_pending: "请把选中内容整理为一条待确认事项，说明需要确认的问题、当前已知信息和原文依据。",
};

type WorkspaceTab = "ask" | "insights";

interface AiWorkspaceViewState {
  tab: WorkspaceTab;
  threadId: string | null;
}

function readWorkspaceViewState(meetingId: string): AiWorkspaceViewState {
  try {
    const raw = window.sessionStorage.getItem(`meeting-copilot-ai-view:${meetingId}`);
    if (!raw) return { tab: "insights", threadId: null };
    const parsed = JSON.parse(raw) as Partial<AiWorkspaceViewState>;
    return {
      tab: parsed.tab === "ask" ? parsed.tab : "insights",
      threadId: typeof parsed.threadId === "string" ? parsed.threadId : null,
    };
  } catch {
    return { tab: "insights", threadId: null };
  }
}

export function AiWorkspace({
  copilotV2,
  captureInactive,
  projectApi,
  meetingId,
  api,
  selection,
  askSelectionNonce,
  selectionAction = "ask",
  preparationRefreshKey = 0,
  knowledgeApi,
  onKnowledgeSource,
  onEntitiesChanged,
  onEvidence,
  onMessage,
  ...railProps
}: AiWorkspaceProps) {
  const [selectedTab, setTab] = useState<WorkspaceTab>(() =>
    !copilotV2 && railProps.coachRuntime?.reason === "disabled_by_setting" ? "ask" : readWorkspaceViewState(meetingId).tab,
  );
  const coachDisabled = !copilotV2 && railProps.coachRuntime?.reason === "disabled_by_setting";
  const tab = selectedTab;
  const legacy = !copilotV2 && !coachDisabled;
  const [scope, setScope] = useState<AskAiScope>("recent");
  const [includeKnowledge, setIncludeKnowledge] = useState(true);
  const [recentMinutes, setRecentMinutes] = useState<1 | 3 | 5 | 10>(3);
  const [chapters, setChapters] = useState<MeetingChapter[]>([]);
  const [chapterId, setChapterId] = useState("");
  const [threads, setThreads] = useState<AskAiThread[]>([]);
  const [savedNoteMessageIds, setSavedNoteMessageIds] = useState<Set<string>>(new Set());
  const [copilotNotes, setCopilotNotes] = useState<MeetingNote[]>([]);
  const [savedEntityKeys, setSavedEntityKeys] = useState<Set<string>>(new Set());
  const [threadId, setThreadId] = useState<string | null>(() => readWorkspaceViewState(meetingId).threadId);
  const [question, setQuestion] = useState("");
  const [pendingQuestion, setPendingQuestion] = useState("");
  const [streamText, setStreamText] = useState("");
  const [asking, setAsking] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [preparation, setPreparation] = useState<MeetingPreparationSnapshot | null>(null);
  const selectionHandled = useRef(0);
  const conversation = useRef<HTMLDivElement>(null);
  const askingRef = useRef(false);
  const [savedAnswerThread, setSavedAnswerThread] = useState<string | null>(null);
  const questionRef = useRef<HTMLTextAreaElement | null>(null);
  const workspaceId = useId();
  const addProjectCandidate = projectApi ? async (factType: "decision" | "action_item", factId: string) => {
    const fact = (factType === "decision" ? railProps.decisionCandidates : railProps.actionItems).find((value) => value.id === factId);
    try {
      if (!fact || fact.status !== "confirmed" || fact.evidenceStatus === "stale") throw new Error("请先人工确认当前会议事项，再加入项目候选。");
      const context = await projectApi.getMeetingState(meetingId);
      if (!context.projectId || context.revision === null) throw new Error("请先保存本场项目资料范围。");
      const source = await projectApi.getSource({ sourceType: "meeting_entity", sourceId: fact.id, projectId: context.projectId, meetingId });
      if (source.version !== fact.version) throw new Error("会议事项已更新，请刷新本场内容后重新加入候选。");
      const task = factType === "action_item" ? railProps.actionItems.find((value) => value.id === factId) : null;
      await projectApi.createProposal(context.projectId, [{ action: "create", type: factType === "decision" ? "decision" : "task", text: fact.text, status: "active", ...(task ? { owner: task.owner, due: task.deadline } : {}), sourceRefs: [source] }], context.revision, meetingId);
      onMessage("已加入项目候选，请在资料库的项目状态中审核；尚未进入项目 Wiki。");
    } catch (e) { onMessage(e instanceof Error ? e.message : "项目候选保存失败，请重试。"); }
  } : undefined;

  useEffect(() => {
    const timer = window.setTimeout(() => {
      try {
        window.sessionStorage.setItem(
          `meeting-copilot-ai-view:${meetingId}`,
          JSON.stringify({ tab: selectedTab, threadId } satisfies AiWorkspaceViewState),
        );
      } catch {
        // The workspace still works when browser storage is unavailable.
      }
    }, 0);
    return () => window.clearTimeout(timer);
  }, [meetingId, selectedTab, threadId]);

  const loadThreads = useCallback(async (preferredThreadId?: string | null) => {
    const nextThreads = await api.getAskThreads?.(meetingId) ?? [];
    setThreads(nextThreads);
    setThreadId((current) => {
      const preferred = preferredThreadId || current;
      return nextThreads.some((thread) => thread.threadId === preferred)
        ? preferred
        : nextThreads.at(-1)?.threadId ?? null;
    });
    return nextThreads;
  }, [api, meetingId]);

  const loadWorkspace = useCallback(async (preferredThreadId?: string | null) => {
    const [, nextChapters, nextNotes] = await Promise.all([
      loadThreads(preferredThreadId),
      api.getChapters?.(meetingId) ?? Promise.resolve([]),
      api.listNotes?.({ meetingId, status: "all" }) ?? Promise.resolve([]),
    ]);
    setChapters(nextChapters);
    setCopilotNotes(nextNotes.filter((note) => note.sourceKind === "manual" && note.title.startsWith("实时副驾 · ")));
    setSavedNoteMessageIds(new Set(nextNotes.flatMap((note) => note.sourceMessageId ? [note.sourceMessageId] : [])));
    setChapterId((current) => current || nextChapters.at(-1)?.chapterId || "");
  }, [api, meetingId, loadThreads]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    void loadWorkspace().catch((loadError) => {
      if (!cancelled) setError(loadError instanceof Error ? loadError.message : "AI 工作区加载失败");
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => { cancelled = true; };
  }, [loadWorkspace, preparationRefreshKey]);

  useEffect(() => {
    if (!legacy || !api.getMeetingPreparation) return;
    let cancelled = false;
    void api.getMeetingPreparation(meetingId).then((value) => {
      if (!cancelled) setPreparation(value);
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [api, meetingId, preparationRefreshKey, legacy]);

  useEffect(() => {
    if (scope === "selection" && !selection) setScope("recent");
  }, [scope, selection]);

  const currentThread = useMemo(
    () => threads.find((thread) => thread.threadId === threadId) ?? null,
    [threadId, threads],
  );

  const reloadAnswer = async (id: string, threadsOnly = false) => {
    try {
      if (threadsOnly) await loadThreads(id);
      else await loadWorkspace(id);
      setSavedAnswerThread(null);
    } catch {
      setSavedAnswerThread(id);
    }
  };

  // The server may have persisted the turn before the browser lost the final packet.
  const findSavedTurn = async (text: string) => {
    const known = new Set(threads.flatMap((item) => item.messages.map((m) => m.messageId)));
    const refreshed = await loadThreads(threadId);
    return refreshed.find((item) => (!threadId || item.threadId === threadId) && item.messages.some((m, i) => {
      const reply = item.messages[i + 1];
      return !known.has(m.messageId) && m.role === "user" && m.content.trim() === text
        && reply?.role === "assistant" && reply.status === "completed" && reply.evidenceStatus !== "stale";
    }));
  };

  const ask = async (questionOverride?: string) => {
    const normalizedQuestion = (questionOverride ?? question).trim();
    const effectiveScope: AskAiScope = questionOverride ? "selection" : scope;
    if (!normalizedQuestion || asking || askingRef.current) return;
    if (!api.askMeeting) {
      setError("当前版本未启用 Ask AI");
      return;
    }
    if (effectiveScope === "selection" && !selection?.segmentIds.length) {
      setError("请先在会议文字中选中内容");
      return;
    }
    if (effectiveScope === "chapter" && !chapterId) {
      setError("当前还没有可用章节");
      return;
    }
    askingRef.current = true;
    setAsking(true);
    setError(null);
    setPendingQuestion(normalizedQuestion);
    if (!questionOverride) setQuestion("");
    setStreamText("");
    try {
      const result = await api.askMeeting(
        meetingId,
        {
          question: normalizedQuestion,
          scope: effectiveScope,
          threadId,
          segmentIds: effectiveScope === "selection" ? selection?.segmentIds : undefined,
          chapterId: effectiveScope === "chapter" ? chapterId : undefined,
          recentMinutes: effectiveScope === "recent" ? recentMinutes : undefined,
          includeKnowledge: effectiveScope === "project" || includeKnowledge,
        },
        (delta) => setStreamText((current) => current + delta),
      );
      await reloadAnswer(result.threadId);
      if (result.message.evidenceStatus === "stale" || result.message.errorClass === "EvidenceSuperseded") {
        onMessage("依据已变化，旧回答已保留供核对，请重新提问。");
        setQuestion((draft) => draft || normalizedQuestion);
      } else if (result.message.status !== "completed") {
        setError("本次回答未完成，历史内容已保留。请重试提问。");
        setQuestion((draft) => draft || normalizedQuestion);
      } else {
        onMessage("AI 回答已保存");
      }
    } catch (askError) {
      const saved = await findSavedTurn(normalizedQuestion).catch(() => null);
      if (saved) {
        setThreadId(saved.threadId);
        onMessage("AI 回答已保存");
        return;
      }
      setError(askError instanceof Error ? askError.message : "AI 回答失败");
      setQuestion((draft) => draft || normalizedQuestion);
    } finally {
      askingRef.current = false;
      setAsking(false);
      setPendingQuestion("");
      setStreamText("");
    }
  };

  const saveMessageAsEntity = async (message: AskAiMessage, kind: "decision_candidate" | "action_item") => {
    if (!api.createMeetingEntity || message.evidenceStatus === "stale" || message.errorClass === "EvidenceSuperseded") return;
    const key = `${message.messageId}:${kind}`;
    if (savedEntityKeys.has(key)) return;
    try {
      await api.createMeetingEntity(meetingId, {
        kind,
        text: message.content,
        sourceMessageId: message.messageId,
        evidence: message.evidence.filter(isTranscriptEvidence),
        sourceEvidence: message.evidence.filter((item) => item.sourceType === "document" || item.sourceType === "project_state"),
      });
      setSavedEntityKeys((current) => new Set(current).add(key));
      onEntitiesChanged?.();
      onMessage(kind === "decision_candidate" ? "已保存为候选事实" : "已保存为候选行动项");
    } catch (saveError) {
      onMessage(saveError instanceof Error ? saveError.message : "保存失败");
    }
  };

  const focusQuestion = () => window.requestAnimationFrame(() => questionRef.current?.focus());

  const followUp = (card: CopilotCard) => {
    const excerpt = card.body.replace(/[*#`>]/g, "").trim().slice(0, 240);
    const context = `关于副驾建议「${card.headline || "本场讨论"}」\n${excerpt}\n追问：`;
    setScope("meeting");
    setQuestion((draft) => (context + draft).slice(0, 4000));
    setTab("ask");
    focusQuestion();
  };

  // Consume an explicit gesture once. Changes to the browser selection, a streamed
  // answer or a snapshot refresh must never submit the same paid question twice.
  useEffect(() => {
    if (!askSelectionNonce || !selection || selectionHandled.current === askSelectionNonce) return;
    setTab("ask");
    setScope("selection");
  }, [askSelectionNonce, selection]);

  // Wait for the new tab to mount and any previous turn to settle. Read the
  // current submit function so we never send against an outdated thread.
  useEffect(() => {
    if (!askSelectionNonce || !selection || selectionHandled.current === askSelectionNonce) return;
    if (askingRef.current || tab !== "ask" || scope !== "selection") return;
    selectionHandled.current = askSelectionNonce;
    const prompt = SELECTION_ACTION_PROMPTS[selectionAction];
    if (prompt) {
      const quote = selection.text.slice(0, 3600);
      void ask(`${prompt}\n\n选中原文：${quote}`);
    } else focusQuestion();
  });

  useEffect(() => {
    const el = conversation.current;
    if (tab === "ask" && el && (pendingQuestion || currentThread)) el.scrollTop = el.scrollHeight;
  }, [tab, pendingQuestion, currentThread]);

  const requestCoachRefinement = async (answerId: string, request: string) => {
    if (!api.requestRealtimeCoach) throw new Error("当前版本未启用 Pi 回答精修");
    return api.requestRealtimeCoach(meetingId, request, answerId);
  };
  const getCoachRequestStatus = useCallback((jobId: string, signal?: AbortSignal) => {
    if (!api.getCoachRequestStatus) return Promise.reject(new Error("任务进度接口不可用"));
    return api.getCoachRequestStatus(meetingId, jobId, signal);
  }, [api, meetingId]);
  const getCoachRequestOutcome = useCallback((jobId: string, signal?: AbortSignal) => {
    if (!api.getCoachRequestOutcome) return Promise.reject(new Error("请求结果接口不可用"));
    return api.getCoachRequestOutcome(meetingId, jobId, signal);
  }, [api, meetingId]);
  const requestContribution = async (intent: import("../../api/client").ContributionIntent) => {
    if (!api.requestRealtimeCoach) throw new Error("当前服务尚未提供现场贡献，请检查 AI 连接。");
    // The host captures the current discussion and source revision. An inferred
    // display topic is not necessarily the persistent discussion identity.
    return api.requestRealtimeCoach(meetingId, "", null, undefined, { intent });
  };
  const readDiscussion = useCallback((signal?: AbortSignal) => api.getDiscussion ? api.getDiscussion(meetingId, signal) : Promise.resolve(null), [api, meetingId]);
  const updateDiscussion = useCallback((item: import("../../api/client").DiscussionWorkItem, changes: { title?: string; context?: Record<string, unknown>; state?: string }) => {
    if (!api.updateDiscussion) return Promise.reject(new Error("当前服务尚未支持议题纠正。"));
    return api.updateDiscussion(meetingId, item, changes);
  }, [api, meetingId]);

  const availableTabs: WorkspaceTab[] = ["insights", "ask"];
  const selectAdjacentTab = (event: ReactKeyboardEvent<HTMLButtonElement>, currentTab: WorkspaceTab) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const currentIndex = availableTabs.indexOf(currentTab);
    const nextIndex = event.key === "Home"
      ? 0
      : event.key === "End"
        ? availableTabs.length - 1
        : (currentIndex + (event.key === "ArrowRight" ? 1 : -1) + availableTabs.length) % availableTabs.length;
    const nextTab = availableTabs[nextIndex];
    setTab(nextTab);
    window.requestAnimationFrame(() => document.getElementById(`${workspaceId}-tab-${nextTab}`)?.focus());
  };

  return (
    <aside className="ai-workspace" aria-label="会议 AI 工作区">
      <div className="ai-workspace-tabs" role="tablist" aria-label="AI 工作区视图">
        <button
            id={`${workspaceId}-tab-insights`}
            type="button"
            role="tab"
            aria-selected={tab === "insights"}
            aria-controls={`${workspaceId}-panel-insights`}
            tabIndex={tab === "insights" ? 0 : -1}
            className={tab === "insights" ? "is-selected" : ""}
            onClick={() => setTab("insights")}
            onKeyDown={(event) => selectAdjacentTab(event, "insights")}
          >
            <Sparkles size={15} aria-hidden="true" />实时副驾
          </button>
        <button
          id={`${workspaceId}-tab-ask`}
          type="button"
          role="tab"
          aria-selected={tab === "ask"}
          aria-controls={`${workspaceId}-panel-ask`}
          tabIndex={tab === "ask" ? 0 : -1}
          className={tab === "ask" ? "is-selected" : ""}
          onClick={() => setTab("ask")}
          onKeyDown={(event) => selectAdjacentTab(event, "ask")}
        >
          <MessageSquareText size={15} />询问 AI
        </button>
      </div>

      {tab === "insights" || copilotV2 ? (
        <div
          id={`${workspaceId}-panel-insights`}
          className="ai-workspace-panel"
          hidden={tab !== "insights"}
          role="tabpanel"
          aria-labelledby={`${workspaceId}-tab-insights`}
          tabIndex={0}
        >
          {copilotV2 ? <CopilotV2Panel key={meetingId} state={copilotV2} meetingId={meetingId}
            captureInactive={captureInactive} api={api} onEvidence={onEvidence} notes={copilotNotes} onFollowUp={followUp}
            onSaved={(note) => setCopilotNotes((current) => [...current, note])} /> : coachDisabled ? (
              <p className="copilot-disabled-hint">实时副驾已关闭。可在 AI 设置中开启，或切换到「询问 AI」手动提问。</p>
            ) : <NowRail
            key={meetingId}
            {...railProps}
            viewStateKey={meetingId}
            activeCoachSkillId={preparation?.presetId ?? "general"}
            onEvidence={onEvidence}
            sourceMeetingId={meetingId}
            knowledgeApi={knowledgeApi}
            onKnowledgeSource={onKnowledgeSource}
            onProjectCandidate={addProjectCandidate}
            onMessage={onMessage}
            onCoachRefine={railProps.coachRuntime?.reason === "disabled_by_setting" ? undefined : requestCoachRefinement}
            onContribute={railProps.coachRuntime?.reason === "disabled_by_setting" ? undefined : requestContribution}
            onOpenAsk={() => setTab("ask")}
            onReadDiscussion={api.getDiscussion ? readDiscussion : undefined}
            onUpdateDiscussion={api.updateDiscussion ? updateDiscussion : undefined}
            onCoachRequestStatus={getCoachRequestStatus}
            onCoachRequestOutcome={api.getCoachRequestOutcome ? getCoachRequestOutcome : undefined}
          />}
        </div>
      ) : null}
      {tab === "ask" && (
        <div
          id={`${workspaceId}-panel-ask`}
          className="ask-ai-panel"
          role="tabpanel"
          aria-labelledby={`${workspaceId}-tab-ask`}
          tabIndex={0}
        >
          <div className="ask-ai-toolbar">
            <select value={threadId ?? ""} onChange={(event) => setThreadId(event.target.value || null)} aria-label="AI 对话">
              <option value="">新对话</option>
              {threads.map((thread) => <option key={thread.threadId} value={thread.threadId}>{thread.title}</option>)}
            </select>
            <button className="icon-button icon-button--small" type="button" onClick={() => setThreadId(null)} title="新建对话" aria-label="新建对话">
              <Plus size={16} />
            </button>
          </div>

          <RecentDiscussion {...railProps} onEvidence={onEvidence} />
          <div className="ask-ai-conversation" aria-live="polite" ref={conversation}>
            {railProps.actionItems.length + railProps.risks.length + railProps.decisionCandidates.length > 0 && (
              <details className="ask-meeting-facts">
                <summary>会议事实与待办</summary>
                <MeetingFactsPanel {...railProps} onProjectCandidate={addProjectCandidate} knowledgeApi={knowledgeApi}
                  sourceMeetingId={meetingId} onKnowledgeSource={onKnowledgeSource} onEvidence={onEvidence} onMessage={onMessage} />
              </details>
            )}
            {loading ? <p className="ask-ai-empty"><LoaderCircle className="spin" size={18} />正在加载对话</p> : null}
            {currentThread?.messages.map((message) => (
              <AskMessage key={message.messageId} message={message} api={api} meetingId={meetingId}
                knowledgeApi={knowledgeApi} onEvidence={onEvidence} onDocument={onKnowledgeSource}
                savedEntityKeys={savedEntityKeys} onSaveEntity={saveMessageAsEntity}
                savedNote={savedNoteMessageIds.has(message.messageId)}
                onSaved={() => {
                  setSavedNoteMessageIds((current) => new Set(current).add(message.messageId));
                  onMessage("已保存到笔记");
                }} />
            ))}
            {asking ? (
              <>
                <article className="ask-ai-message ask-ai-message--user"><span>你</span><p>{pendingQuestion}</p></article>
                <article className="ask-ai-message ask-ai-message--assistant ask-ai-message--streaming">
                  <span>AI</span>
                  {streamText ? <div><ReactMarkdown skipHtml disallowedElements={["img"]}>{streamText}</ReactMarkdown></div> : <p><LoaderCircle className="spin" size={15} />正在读取会议上下文</p>}
                </article>
              </>
            ) : null}
          </div>

          <div className="ask-ai-composer">
            <div className="ask-ai-scope-row">
              <select value={scope} onChange={(event) => setScope(event.target.value as AskAiScope)} aria-label="提问范围">
                {(Object.keys(SCOPE_LABELS) as AskAiScope[]).map((value) => (
                  <option key={value} value={value} disabled={(value === "selection" && !selection) || (value === "project" && !knowledgeApi)}>{SCOPE_LABELS[value]}</option>
                ))}
              </select>
              {scope === "chapter" ? (
                <select value={chapterId} onChange={(event) => setChapterId(event.target.value)} aria-label="选择章节">
                  {chapters.map((chapter) => <option key={chapter.chapterId} value={chapter.chapterId}>{chapter.index}. {chapter.title}</option>)}
                </select>
              ) : null}
              {scope === "recent" ? (
                <select value={recentMinutes} onChange={(event) => setRecentMinutes(Number(event.target.value) as 1 | 3 | 5 | 10)} aria-label="最近内容时间范围">
                  {[1, 3, 5, 10].map((minutes) => <option value={minutes} key={minutes}>最近 {minutes} 分钟</option>)}
                </select>
              ) : null}
            </div>
            {scope !== "project" && knowledgeApi ? <label><input type="checkbox" checked={includeKnowledge} onChange={(event) => setIncludeKnowledge(event.target.checked)} disabled={asking} />同时参考本场附件和已确认的项目资料</label> : scope === "project" ? <p>只询问本场已启用附件及所选项目范围内的已确认资料；不要求已有语音文字。</p> : null}
            {scope === "selection" && selection ? <blockquote>{selection.text}</blockquote> : null}
            <div className="ask-ai-input-row">
              <textarea
                ref={questionRef}
                value={question}
                onChange={(event) => setQuestion(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    void ask();
                  }
                }}
                placeholder="询问决策、风险、上下文或下一步"
                rows={3}
                maxLength={4_000}
                disabled={asking}
              />
              <button className="ask-ai-send" type="button" onClick={() => void ask()} disabled={asking || !question.trim()} title="发送" aria-label="发送问题">
                {asking ? <LoaderCircle className="spin" size={17} /> : <Send size={17} />}
              </button>
            </div>
            {savedAnswerThread ? (
              <div className="inline-warning" role="status">
                回答已保存，列表刷新失败。无需再次提问。
                <button type="button" className="secondary-button" onClick={() => void reloadAnswer(savedAnswerThread, true)}>重新加载回答</button>
              </div>
            ) : null}
            {error ? <p className="inline-error" role="alert">{error}</p> : null}
          </div>
        </div>
      )}
    </aside>
  );
}
