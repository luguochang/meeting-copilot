import type { KnowledgeApi } from "../../api/knowledge";
import type { ProjectOutcomesApi } from "../../api/projectOutcomes";
import { MeetingProjectState } from "../project-workspace/MeetingProjectState";
import type { MemoryApi } from "../../api/memory";
import { MemoryPanel } from "../memory/MemoryPanel";
import { isTranscriptEvidence } from "../../api/sourceEvidence";
import { MeetingKnowledgeScope } from "../knowledge-library/MeetingKnowledgeScope";
import { ProjectBriefingCard } from "./ProjectBriefingCard";
import { SourceEvidenceList } from "../knowledge-library/SourceEvidenceList";
import { Check, ChevronDown, ChevronUp, Clock3, FileCheck2, ListTodo, LoaderCircle, MessageSquareText, Plus, Quote, Save, Send, Target } from "lucide-react";
import { SaveAskNoteButton } from "../notes/SaveAskNoteButton";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ComponentProps, type KeyboardEvent as ReactKeyboardEvent } from "react";
import ReactMarkdown from "react-markdown";
import type { MeetingApi } from "../../api/client";
import type { AskAiMessage, AskAiScope, AskAiThread, MeetingChapter, MeetingPreparationSnapshot } from "../../domain/events";
import { NowRail } from "./NowRail";
import { MeetingFactsPanel } from "./MeetingFactsPanel";
import type { TranscriptSelection, TranscriptSelectionAction } from "./TranscriptPane";

interface AiWorkspaceProps extends ComponentProps<typeof NowRail> {
  memoryApi?: MemoryApi;
  projectApi?: ProjectOutcomesApi;
  meetingId: string;
  api: MeetingApi;
  selection: TranscriptSelection | null;
  askSelectionNonce: number;
  selectionAction?: TranscriptSelectionAction;
  preparationRefreshKey?: number;
  knowledgeApi?: KnowledgeApi;
  onKnowledgeContextSaved?: () => void;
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
  explain: "请解释选中内容的含义、上下文和影响，不要补充原文没有依据的信息。",
  extract_action_items: "请从选中内容提炼行动项，列出事项、负责人和截止时间；原文未说明的字段标记为待确认。",
  mark_pending: "请把选中内容整理为一条待确认事项，说明需要确认的问题、当前已知信息和原文依据。",
};

const CATCH_UP_PROMPT = "我刚错过了什么？请用 3 至 6 条简洁要点说明刚才讨论的主题、已确认结论和仍待确认的问题，并给出原文时间依据。";
type WorkspaceTab = "ask" | "insights" | "context";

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
      tab: parsed.tab === "ask" || parsed.tab === "context" ? parsed.tab : "insights",
      threadId: typeof parsed.threadId === "string" ? parsed.threadId : null,
    };
  } catch {
    return { tab: "insights", threadId: null };
  }
}

function assistantEvidence(message: AskAiMessage): string | null {
  return message.evidence.find(isTranscriptEvidence)?.segmentId ?? null;
}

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

export function AiWorkspace({
  memoryApi,
  projectApi,
  meetingId,
  api,
  selection,
  askSelectionNonce,
  selectionAction = "ask",
  preparationRefreshKey = 0,
  knowledgeApi,
  onKnowledgeSource,
  onKnowledgeContextSaved,
  onEntitiesChanged,
  onEvidence,
  onMessage,
  ...railProps
}: AiWorkspaceProps) {
  const [selectedTab, setTab] = useState<WorkspaceTab>(() => readWorkspaceViewState(meetingId).tab);
  const coachDisabled = railProps.coachRuntime?.reason === "disabled_by_setting";
  const tab = coachDisabled && selectedTab === "insights" ? "ask" : selectedTab;
  const [scope, setScope] = useState<AskAiScope>("recent");
  const [includeKnowledge, setIncludeKnowledge] = useState(true);
  const [knowledgeRefresh, setKnowledgeRefresh] = useState(0);
  const [boundProject, setBoundProject] = useState<{ meetingId: string; projectId: string | null }>();
  const memoryProjectId = boundProject?.meetingId === meetingId ? boundProject.projectId : null;
  const [recentMinutes, setRecentMinutes] = useState<1 | 3 | 5 | 10>(3);
  const [recentContextOpen, setRecentContextOpen] = useState(true);
  const [recentContextExpanded, setRecentContextExpanded] = useState(false);
  const [chapters, setChapters] = useState<MeetingChapter[]>([]);
  const [chapterId, setChapterId] = useState("");
  const [threads, setThreads] = useState<AskAiThread[]>([]);
  const [savedNoteMessageIds, setSavedNoteMessageIds] = useState<Set<string>>(new Set());
  const [savedEntityKeys, setSavedEntityKeys] = useState<Set<string>>(new Set());
  const [threadId, setThreadId] = useState<string | null>(() => readWorkspaceViewState(meetingId).threadId);
  const [question, setQuestion] = useState("");
  const [pendingQuestion, setPendingQuestion] = useState("");
  const [streamText, setStreamText] = useState("");
  const [asking, setAsking] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [preparation, setPreparation] = useState<MeetingPreparationSnapshot | null>(null);
  const [preparationVersionCount, setPreparationVersionCount] = useState(0);
  const [contextGoal, setContextGoal] = useState("");
  const [contextRole, setContextRole] = useState("");
  const [contextFocus, setContextFocus] = useState("");
  const [contextSaving, setContextSaving] = useState(false);
  const askingRef = useRef(false);
  const [savedAnswerThread, setSavedAnswerThread] = useState<string | null>(null);
  const questionRef = useRef<HTMLTextAreaElement | null>(null);
  const workspaceId = useId();
  useEffect(() => {
    if (!knowledgeApi || tab !== "context") return;
    const controller = new AbortController();
    void knowledgeApi.getMeetingContext(meetingId, controller.signal).then((context) => {
      if (!controller.signal.aborted) setBoundProject({ meetingId, projectId: context.projectId });
    }).catch(() => { if (!controller.signal.aborted) setBoundProject(undefined); });
    return () => controller.abort();
  }, [knowledgeApi, knowledgeRefresh, meetingId, tab]);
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
      setKnowledgeRefresh((value) => value + 1);
    } catch (e) { onMessage(e instanceof Error ? e.message : "项目候选保存失败，请重试。"); }
  } : undefined;

  useEffect(() => {
    const stored = readWorkspaceViewState(meetingId);
    setTab(stored.tab);
    setThreadId(stored.threadId);
  }, [meetingId]);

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
  }, [loadWorkspace, knowledgeRefresh]);

  useEffect(() => {
    if (!api.getMeetingPreparation) return;
    let cancelled = false;
    void Promise.all([
      api.getMeetingPreparation(meetingId),
      api.getMeetingPreparationVersions?.(meetingId) ?? Promise.resolve([]),
    ]).then(([nextPreparation, versions]) => {
      if (cancelled) return;
      setPreparation(nextPreparation);
      setPreparationVersionCount(versions.length);
      setContextGoal(nextPreparation.meetingGoal ?? "");
      setContextRole(nextPreparation.participantRole ?? "");
      setContextFocus(nextPreparation.focusPoints.join("、"));
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [api, meetingId, preparationRefreshKey]);

  useEffect(() => {
    if (!askSelectionNonce || !selection) return;
    setTab("ask");
    setScope("selection");
    const prompt = SELECTION_ACTION_PROMPTS[selectionAction];
    if (prompt) setQuestion(prompt);
    window.requestAnimationFrame(() => questionRef.current?.focus());
  }, [askSelectionNonce, selection, selectionAction]);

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
    const effectiveScope: AskAiScope = questionOverride === CATCH_UP_PROMPT ? "recent" : scope;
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
    setQuestion("");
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
          intent: questionOverride === CATCH_UP_PROMPT ? "catch_up" : undefined,
          includeKnowledge: effectiveScope === "project" || includeKnowledge,
        },
        (delta) => setStreamText((current) => current + delta),
      );
      await reloadAnswer(result.threadId);
      if (result.message.evidenceStatus === "stale" || result.message.errorClass === "EvidenceSuperseded") {
        onMessage("依据已变化，旧回答已保留供核对，请重新提问。");
        setQuestion(normalizedQuestion);
      } else if (result.message.status !== "completed") {
        setError("本次回答未完成，历史内容已保留。请重试提问。");
        setQuestion(normalizedQuestion);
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
      setQuestion(normalizedQuestion);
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

  const saveMeetingContext = async () => {
    if (!preparation || contextSaving) return;
    setContextSaving(true);
    try {
      await api.saveMeetingPreparation(meetingId, {
        hotwords: preparation.hotwords,
        inputSource: preparation.inputSource,
        inputDeviceId: preparation.inputDeviceId,
        inputDeviceName: preparation.inputDeviceName,
        noticeAcknowledged: true,
        liveAnalysisProfile: preparation.liveAnalysisProfile ?? "legacy",
        presetId: preparation.presetId,
        meetingGoal: contextGoal.trim() || null,
        participantRole: contextRole.trim() || null,
        focusPoints: contextFocus.split(/[，,、;；\n]/).map((item) => item.trim()).filter(Boolean),
        outputFormat: preparation.outputFormat,
        proactiveSuggestionPolicy: preparation.proactiveSuggestionPolicy,
      });
      const [nextPreparation, versions] = await Promise.all([
        api.getMeetingPreparation?.(meetingId),
        api.getMeetingPreparationVersions?.(meetingId) ?? Promise.resolve([]),
      ]);
      if (nextPreparation) setPreparation(nextPreparation);
      setPreparationVersionCount(versions.length);
      onMessage("会议关注点已保存，新版本将用于后续 AI 理解");
    } catch (saveError) {
      onMessage(saveError instanceof Error ? saveError.message : "会议关注点保存失败");
    } finally {
      setContextSaving(false);
    }
  };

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

  const historyContext = railProps.recentContextHistory ?? [];
  const fallbackContext = historyContext.length ? [] : [
    railProps.currentTopic ? {
      contextId: `topic:${railProps.currentTopic.id}`,
      kind: "topic" as const,
      title: railProps.currentTopic.text,
      summary: null,
      updatedAtMs: railProps.currentTopic.updatedAtMs ?? 0,
      evidenceSegmentIds: railProps.currentTopic.evidenceSegmentIds,
    } : null,
    ...railProps.decisionCandidates.filter((item) => item.status === "confirmed").map((item) => ({
      contextId: `decision:${item.id}`,
      kind: "decision" as const,
      title: item.text,
      summary: null,
      updatedAtMs: item.updatedAtMs,
      evidenceSegmentIds: item.evidenceSegmentIds,
    })),
    ...railProps.openQuestions.filter((item) => ["open", "carried_over", "unknown"].includes(item.status)).map((item) => ({
      contextId: `question:${item.id}`,
      kind: "question" as const,
      title: item.text,
      summary: null,
      updatedAtMs: item.updatedAtMs ?? 0,
      evidenceSegmentIds: item.evidenceSegmentIds,
    })),
  ].filter((item): item is NonNullable<typeof item> => item !== null);
  const recentContextItems = [...historyContext, ...fallbackContext]
    .sort((left, right) => right.updatedAtMs - left.updatedAtMs)
    .slice(0, 10);
  const visibleRecentContext = recentContextExpanded ? recentContextItems : recentContextItems.slice(0, 5);
  const availableTabs: WorkspaceTab[] = coachDisabled ? ["ask", "context"] : ["insights", "ask", "context"];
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
        {!coachDisabled && (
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
            实时教练
          </button>
        )}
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
        {(
          <button
            id={`${workspaceId}-tab-context`}
            type="button"
            role="tab"
            aria-selected={tab === "context"}
            aria-controls={`${workspaceId}-panel-context`}
            tabIndex={tab === "context" ? 0 : -1}
            className={tab === "context" ? "is-selected" : ""}
            onClick={() => setTab("context")}
            onKeyDown={(event) => selectAdjacentTab(event, "context")}
          >
            <Target size={15} />会议目标
          </button>
        )}
      </div>

      {tab === "insights" ? (
        <div
          id={`${workspaceId}-panel-insights`}
          className="ai-workspace-panel"
          role="tabpanel"
          aria-labelledby={`${workspaceId}-tab-insights`}
          tabIndex={0}
        >
          <NowRail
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
          />
        </div>
      ) : tab === "context" ? (
        <section
          id={`${workspaceId}-panel-context`}
          className="meeting-context-panel"
          role="tabpanel"
          aria-labelledby={`${workspaceId}-tab-context`}
          tabIndex={0}
        >
          {memoryProjectId && <ProjectBriefingCard projectId={memoryProjectId} currentMeetingId={meetingId} />}
          {api.getMeetingPreparation ? <><header>
            <div><span>会中上下文</span><strong>会议目标</strong></div>
            <small>{preparation ? `版本 ${preparation.version} · 共 ${Math.max(preparationVersionCount, preparation.version)} 个版本` : "正在加载"}</small>
          </header>
          {preparation ? <p className="preflight-help">本场主要帮助：{preparation.liveAnalysisProfile === "participation" ? "帮助我参与讨论" : "优先回答听到的问题"}。会中修改目标或提出单次贡献会保留这个方式。</p> : null}
          <label>
            <span>本次会议目标</span>
            <textarea value={contextGoal} onChange={(event) => setContextGoal(event.target.value)} maxLength={2_000} placeholder="明确本次会议需要达成的结果" />
          </label>
          <label>
            <span>我的角色</span>
            <input value={contextRole} onChange={(event) => setContextRole(event.target.value)} maxLength={200} placeholder="例如：产品负责人、技术评审人" />
          </label>
          <label>
            <span>重点关注</span>
            <textarea value={contextFocus} onChange={(event) => setContextFocus(event.target.value)} maxLength={1_200} placeholder="用逗号分隔关注点" />
          </label>
          <p>修改只影响后续 AI 理解，已生成内容和历史版本保持不变。</p>
          <button className="primary-button" type="button" onClick={() => void saveMeetingContext()} disabled={!preparation || contextSaving}>
            {contextSaving ? <LoaderCircle className="spin" size={15} /> : <Save size={15} />}
            {contextSaving ? "正在保存" : "保存新版本"}
          </button>
          </> : <header><strong>会议上下文</strong></header>}
          {knowledgeApi ? <MeetingKnowledgeScope api={knowledgeApi} meetingId={meetingId} onSaved={() => { setKnowledgeRefresh((value) => value + 1); onKnowledgeContextSaved?.(); }} /> : null}
          {projectApi ? <MeetingProjectState api={projectApi} knowledgeApi={knowledgeApi} meetingId={meetingId} refreshKey={knowledgeRefresh + preparationRefreshKey} onDocument={onKnowledgeSource} /> : null}
          {memoryApi ? <MemoryPanel key={`${meetingId}:${memoryProjectId}`} api={memoryApi} projectApi={projectApi} projectId={memoryProjectId} meetingId={meetingId} onChanged={() => { setKnowledgeRefresh((value) => value + 1); onKnowledgeContextSaved?.(); }} onDocument={(source) => { if (!knowledgeApi || !onKnowledgeSource || !source.documentId || !source.versionId) return; void knowledgeApi.getMeetingContext(meetingId).then((context) => onKnowledgeSource({ sourceType: "document", sourceId: source.sourceId, documentId: source.documentId!, projectId: source.projectId, title: source.title ?? "项目资料", versionId: source.versionId!, version: source.version, contentHash: source.contentHash, locator: source.locator, quote: source.quote, contextRevision: context.revision }, meetingId)).catch((e) => onMessage(e instanceof Error ? e.message : "来源不可用，请重新核对。")); }} /> : null}
          <MeetingFactsPanel {...railProps} onProjectCandidate={addProjectCandidate} knowledgeApi={knowledgeApi} sourceMeetingId={meetingId} onKnowledgeSource={onKnowledgeSource} onEvidence={onEvidence} onMessage={onMessage} />
        </section>
      ) : (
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

          <section className="recent-context-strip" aria-label="刚刚讨论">
            <button type="button" onClick={() => setRecentContextOpen((current) => !current)} aria-expanded={recentContextOpen}>
              <span><Clock3 size={14} />刚刚讨论</span>
              {recentContextOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
            </button>
            {recentContextOpen ? (
              <div className={recentContextItems.length ? undefined : "recent-context-strip__empty"}>
                {recentContextItems.length ? (
                  <ol className="recent-context-timeline" aria-label="最近讨论时间线">
                    {visibleRecentContext.map((item) => {
                      const evidenceId = item.evidenceSegmentIds[0];
                      return (
                        <li key={item.contextId} data-kind={item.kind}>
                          <button type="button" disabled={!evidenceId} onClick={() => evidenceId && onEvidence(evidenceId)}>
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
                ) : <span>暂无可用上下文</span>}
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

          <div className="ask-ai-conversation" aria-live="polite">
            {loading ? <p className="ask-ai-empty"><LoaderCircle className="spin" size={18} />正在加载对话</p> : null}
            {currentThread?.messages.map((message) => (
              <article className={`ask-ai-message ask-ai-message--${message.role}`} key={message.messageId}>
                <span>{message.role === "user" ? "你" : "AI"}</span>
                <div><ReactMarkdown>{message.content || (message.status === "failed" ? "本次回答失败，请重试。" : "")}</ReactMarkdown></div>
                {message.role === "assistant" && (message.evidenceStatus === "stale" || message.errorClass === "EvidenceSuperseded") ? <p className="inline-error" role="status">回答依据已变化或移出范围，此回答已过期，保留内容仅供历史核对。请重新提问。</p> : message.role === "assistant" && message.evidenceStatus === "unknown" ? <p>这一历史回答的依据版本未完整记录，请核对原文。</p> : null}
                {message.role === "assistant" ? <SourceEvidenceList showBadges evidence={message.evidence} api={knowledgeApi} meetingId={meetingId} onTranscript={onEvidence} onDocument={onKnowledgeSource} stale={message.evidenceStatus === "stale" || message.errorClass === "EvidenceSuperseded"} /> : null}
                {message.role === "assistant" && message.status === "completed" && message.evidenceStatus !== "stale" && message.errorClass !== "EvidenceSuperseded" ? (
                  <footer>
                    <button type="button" onClick={() => assistantEvidence(message) && onEvidence(assistantEvidence(message)!)} disabled={!assistantEvidence(message)}>
                      <Quote size={13} />查看依据
                    </button>
                    <SaveAskNoteButton api={api} message={message} alreadySaved={savedNoteMessageIds.has(message.messageId)}
                      onSaved={() => { setSavedNoteMessageIds((current) => new Set(current).add(message.messageId)); onMessage("已保存到笔记"); }} />
                    <button type="button" onClick={() => void saveMessageAsEntity(message, "decision_candidate")} aria-pressed={savedEntityKeys.has(`${message.messageId}:decision_candidate`) || message.pinnedKind === "fact"} disabled={savedEntityKeys.has(`${message.messageId}:decision_candidate`) || message.pinnedKind === "fact"}>
                      {savedEntityKeys.has(`${message.messageId}:decision_candidate`) || message.pinnedKind === "fact" ? <Check size={13} /> : <FileCheck2 size={13} />}
                      {savedEntityKeys.has(`${message.messageId}:decision_candidate`) || message.pinnedKind === "fact" ? "已存事实" : "存为事实"}
                    </button>
                    <button type="button" onClick={() => void saveMessageAsEntity(message, "action_item")} aria-pressed={savedEntityKeys.has(`${message.messageId}:action_item`) || message.pinnedKind === "action_item"} disabled={savedEntityKeys.has(`${message.messageId}:action_item`) || message.pinnedKind === "action_item"}>
                      {savedEntityKeys.has(`${message.messageId}:action_item`) || message.pinnedKind === "action_item" ? <Check size={13} /> : <ListTodo size={13} />}
                      {savedEntityKeys.has(`${message.messageId}:action_item`) || message.pinnedKind === "action_item" ? "已存行动项" : "存为行动项"}
                    </button>
                  </footer>
                ) : null}
              </article>
            ))}
            {asking ? (
              <>
                <article className="ask-ai-message ask-ai-message--user"><span>你</span><p>{pendingQuestion}</p></article>
                <article className="ask-ai-message ask-ai-message--assistant ask-ai-message--streaming">
                  <span>AI</span>
                  {streamText ? <div><ReactMarkdown>{streamText}</ReactMarkdown></div> : <p><LoaderCircle className="spin" size={15} />正在读取会议上下文</p>}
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
              <button className="catch-up-button" type="button" onClick={() => { setScope("recent"); void ask(CATCH_UP_PROMPT); }} disabled={asking}>
                我刚错过了什么
              </button>
            </div>
            {scope !== "project" && knowledgeApi ? <label><input type="checkbox" checked={includeKnowledge} onChange={(event) => setIncludeKnowledge(event.target.checked)} disabled={asking} />同时参考本场已启用附件与所选项目的已确认资料</label> : scope === "project" ? <p>只询问本场已启用附件及所选项目范围内的已确认资料；不要求已有语音文字。</p> : null}
            {scope === "selection" && selection ? <blockquote>{selection.text}</blockquote> : null}
            <div className="ask-ai-input-row">
              <textarea
                ref={questionRef}
                value={question}
                onChange={(event) => setQuestion(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey) {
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
