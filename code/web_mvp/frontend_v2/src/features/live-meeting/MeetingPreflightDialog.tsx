import { EMPTY_KNOWLEDGE_SELECTION, type KnowledgeApi, type MeetingKnowledgeSelection } from "../../api/knowledge";
import { ProjectBriefingCard } from "./ProjectBriefingCard";
import { KnowledgeScopePicker } from "../knowledge-library/KnowledgeScopePicker";
import type { usePreflightKnowledge } from "./usePreflightKnowledge";
import { MeetingAttachments } from "./MeetingAttachments";
import type { MaterialsApi, MaterialSet } from "../../api/materials";
import type { ProjectOutcomesApi } from "../../api/projectOutcomes";
import type { MemoryApi } from "../../api/memory";
import { AudioLines, Copy, FolderOpen, LoaderCircle, Mic, MonitorSpeaker, ShieldCheck, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { engineNames, engineStatusLabel } from "../../api/asrEngine";
import { useAsrEngine } from "../local-capabilities/useAsrEngine";
import { fetchAsrRuntimeStatus, fetchMeetingCorrectionCapability, prepareLocalAsrRefiner } from "../../api/client";
import { motionAwareScrollBehavior } from "../../app/motion";
import { type ProviderStatus, type AsrRuntimeStatus, type MeetingCorrectionCapability, asrPreparationBlocker } from "../../api/schema";
import type { WebCapture } from "./webCapture";
import type { WebAudioMode } from "./webAudioMixer";
import { useWebSoundPreview } from "./useWebSoundPreview";
import { useWebCaptureStart } from "./useWebCaptureStart";
import { usePreflightSound } from "./usePreflightSound";
import {
  type StoragePreflight, type ProviderHealth, generalModelStatus, preflightErrorMessage, readPreflight,
} from "./preflightChecks";
import { NATIVE_CAPTURE_REQUEST_TIMEOUT_MS, operationWithTimeout } from "./preflightMicrophone";
import { PreflightReadiness } from "./PreflightReadiness";
import { PreflightSound } from "./PreflightSound";
import "./meetingClean.css";
import { resolveTauriInvoke } from "../../desktop/tauri";
import type { LiveAnalysisProfile, MeetingCorrectionMode, MeetingPreparationInput } from "../../domain/events";
import { useModalDialog } from "../../components/useModalDialog";

interface MeetingPreflightDialogProps {
  initialProjectId?: string;
  initialWebMode?: WebAudioMode;
  materialsApi?: MaterialsApi;
  materialSet?: MaterialSet | null;
  onMaterialSetChange?(set: MaterialSet | null): void;
  memoryApi?: MemoryApi;
  projectApi?: ProjectOutcomesApi;
  open: boolean;
  busy: boolean;
  initialLiveAnalysisProfile?: LiveAnalysisProfile;
  initialCorrectionMode?: MeetingCorrectionMode;
  liveAnalysisProfileLoading?: boolean;
  liveAnalysisProfileReadKey?: number;
  liveAnalysisProfileError?: string;
  liveAnalysisProfileLocked?: boolean;
  onRetryLiveAnalysisProfile?(): void;
  onCancel(): void;
  knowledgeApi?: KnowledgeApi;
  existingKnowledge?: ReturnType<typeof usePreflightKnowledge>;
  onStart(preparation: MeetingPreparationInput, knowledgeSelection?: MeetingKnowledgeSelection, capture?: WebCapture): Promise<void>;
}
type AiConnectionState = "idle" | "connecting" | "error";

interface ProviderConfigSyncResponse {
  command_status?: string;
  runtime_synced?: boolean;
  errors?: string[];
}

const MEETING_NOTICE = "本次会议将录音并实时转写，用于生成会议建议和会后纪要。原始音频默认仅保存在本机。";
const NOTICE_KEY = "talktrace.recording_notice_ack";

function readNotice() {
  try {
    return window.localStorage.getItem(NOTICE_KEY) === "1";
  } catch {
    return false;
  }
}

function useRecordingNotice(open: boolean) {
  const [confirmed, setConfirmed] = useState(readNotice);
  useEffect(() => { if (open) setConfirmed(readNotice()); }, [open]);
  const confirm = (checked: boolean) => {
    setConfirmed(checked);
    try {
      if (checked) window.localStorage.setItem(NOTICE_KEY, "1");
      else window.localStorage.removeItem(NOTICE_KEY);
    } catch { /* Restricted browsers can still confirm for this visit. */ }
  };
  return [confirmed, confirm] as const;
}

function useDefaultPolicy(open: boolean, api: MemoryApi | undefined, projectId: string | null) {
  type Policy = NonNullable<MeetingPreparationInput["proactiveSuggestionPolicy"]>;
  const [policy, setPolicy] = useState<Policy>("low_frequency");
  useEffect(() => {
    setPolicy("low_frequency");
    if (!open || !api) return;
    const controller = new AbortController();
    void api.preview(projectId, "general", controller.signal)
      .then(preview => {
        if (!controller.signal.aborted) setPolicy(preview.preferences.suggestion_policy ?? "low_frequency");
      }).catch(() => { /* Optional preferences must not block capture. */ });
    return () => controller.abort();
  }, [api, open, projectId]);
  return policy;
}

export function MeetingPreflightDialog({
  materialsApi, materialSet, onMaterialSetChange,
  memoryApi, knowledgeApi, existingKnowledge,
  open, busy: starting, initialProjectId, initialWebMode,
  initialLiveAnalysisProfile = "participation",
  initialCorrectionMode = "llm_only",
  liveAnalysisProfileLoading = false,
  liveAnalysisProfileReadKey = 0,
  liveAnalysisProfileError = "",
  liveAnalysisProfileLocked = false,
  onRetryLiveAnalysisProfile,
  onCancel,
  onStart,
}: MeetingPreflightDialogProps) {
  const { requesting, startShared } = useWebCaptureStart(open);
  const busy = starting || requesting;
  const [newSelection, setNewSelection] = useState<MeetingKnowledgeSelection>(() => ({
    ...EMPTY_KNOWLEDGE_SELECTION, projectId: initialProjectId ?? null,
  }));
  const knowledgeSelection = existingKnowledge?.selection ?? newSelection;
  const [storage, setStorage] = useState<StoragePreflight | null>(null);
  const [providers, setProviders] = useState<ProviderHealth | null>(null);
  const [providerStatus, setProviderStatus] = useState<ProviderStatus | null>(null);
  const [asrRuntime, setAsrRuntime] = useState<AsrRuntimeStatus | null>(null);
  const [selectedCorrectionMode, setCorrectionMode] = useState<MeetingCorrectionMode>(initialCorrectionMode);
  const legacyVisible = asrRuntime?.legacyFunasrVisible === true;
  const resumeLockedMode = !legacyVisible && liveAnalysisProfileLocked && initialCorrectionMode === "local_and_llm";
  const correctionMode = legacyVisible ? selectedCorrectionMode : "llm_only";
  const [correctionCapability, setCorrectionCapability] = useState<MeetingCorrectionCapability | null>(null);
  const [correctionChecking, setCorrectionChecking] = useState(false);
  const [asrPreparing, setAsrPreparing] = useState(false);
  const [asrChecking, setAsrChecking] = useState(false);
  const [asrPreparationError, setAsrPreparationError] = useState<string | null>(null);
  const asrObservation = useRef<{ generation: number; controller: AbortController | null }>({ generation: 0, controller: null });
  const {
    device, refreshDevices, refreshBrowserMicrophones, resetSource, error, message, setError, setMessage, cancelInputCheck,
    startAfterProbe, sourceReady, microphoneReady, checkOnStart, finishProbe, sound, sharing,
  } = usePreflightSound(busy, initialWebMode);
  const preview = useWebSoundPreview(open, sound.webMode, device.inputDeviceId, setError, refreshBrowserMicrophones);
  const { nativeDesktop, inputSource, inputCheck, systemAudioCheck, dualTrackAvailable, checkInput } = sound;
  const [title, setTitle] = useState("");
  const suggestionPolicy = useDefaultPolicy(open, memoryApi, knowledgeSelection.projectId);
  const [materialRecoveryPending, setMaterialRecoveryPending] = useState(false);
  const [noticeAcknowledged, setNoticeAcknowledged] = useRecordingNotice(open);
  const [loading, setLoading] = useState(true);
  const [aiConnectionState, setAiConnectionState] = useState<AiConnectionState>("idle");
  const [aiConnectionError, setAiConnectionError] = useState<string | null>(null);
  useEffect(() => {
    if (open && !liveAnalysisProfileLoading && !liveAnalysisProfileError) setCorrectionMode(initialCorrectionMode);
  }, [initialCorrectionMode, liveAnalysisProfileError, liveAnalysisProfileLoading, liveAnalysisProfileReadKey, open]);
  useEffect(() => {
    if (!open || liveAnalysisProfileLoading || liveAnalysisProfileError) return;
    const controller = new AbortController();
    setCorrectionCapability(null);
    setCorrectionChecking(true);
    void fetchMeetingCorrectionCapability(correctionMode, controller.signal).then((actual) => {
      if (!controller.signal.aborted) setCorrectionCapability(actual?.requestedMode === correctionMode ? actual : null);
    }).finally(() => { if (!controller.signal.aborted) setCorrectionChecking(false); });
    return () => controller.abort();
  }, [correctionMode, liveAnalysisProfileError, liveAnalysisProfileLoading, open]);
  const closeDialog = useCallback(() => {
    cancelInputCheck();
    asrObservation.current.generation += 1;
    asrObservation.current.controller?.abort();
    asrObservation.current.controller = null;
    setNewSelection(EMPTY_KNOWLEDGE_SELECTION);
    onCancel();
  }, [cancelInputCheck, onCancel]);
  const dialogRef = useModalDialog(open, closeDialog, busy);
  const lazy = asrRuntime?.lazyLoading === true;
  const { engine, busy: engineBusy, actionError, unavailable, run } = useAsrEngine(open && lazy && !loading, "prepare");
  const currentEngine = engine?.actual ?? engine?.requested;
  const splitAudio = sound.webMode === "mic_and_meeting_audio" && currentEngine === "sherpa_xasr_960"
    && engine?.browserDualTrack === true;
  const engineLabel = !currentEngine ? "实时转写" : !legacyVisible && currentEngine === "funasr_pytorch"
    ? "当前本地引擎" : engineNames[currentEngine];
  const failed = engine?.status === "failed";
  const engineIssue = lazy ? actionError || (unavailable ? "暂时无法确认语音引擎状态。" : "")
    || (failed ? engine?.message || "本地语音引擎加载失败，请在离线能力页检查或切换引擎。" : "") : "";
  const engineError = !legacyVisible && /FunASR|精修|内存/i.test(engineIssue)
    ? "当前本地引擎不可用，请在「离线能力」检查并启用轻量语音模型。" : engineIssue;
  const engineStatus = engineError ? "准备异常" : engineBusy || !engine ? "准备中" : engineStatusLabel(engine);
  const localAsrAvailable = lazy ? !engineError : providers?.asr?.realtime_asr_available ?? (asrRuntime?.onlineReady === true);
  const realtimeProcessReady = lazy || asrRuntime?.residentEnabled !== true || asrRuntime.onlineReady !== false;
  const needsLocalPreparation = correctionMode === "local_and_llm";
  const statusUnknown = selectedCorrectionMode === "local_and_llm" && !loading && asrRuntime?.residentEnabled == null && !!providers;
  const inputIssue = Boolean(engineError) || (localAsrAvailable && !realtimeProcessReady) || statusUnknown;
  const refreshPreflight = useCallback(async (isCancelled: () => boolean = () => false) => {
    const { storageResult, providerResult, deviceResult, dualTrackResult, asrResult, resolveProvider } = await readPreflight();
    if (isCancelled()) return null;
    setStorage(storageResult);
    setProviders(providerResult);
    setAsrRuntime(asrResult);
    refreshDevices(deviceResult, dualTrackResult);
    setLoading(false);
    const status = await resolveProvider();
    if (isCancelled()) return null;
    setProviderStatus(status);
    return status;
  }, [refreshDevices]);

  useEffect(() => {
    if (!open) return;
    const observation = asrObservation.current;
    let cancelled = false;
    setLoading(true);
    setStorage(null);
    setProviders(null);
    setError(null);
    setMessage(null);
    resetSource();
    setProviderStatus(null);
    setAsrRuntime(null);
    setAsrPreparing(false);
    setAsrChecking(false);
    setAsrPreparationError(null);
    setAiConnectionState("idle");
    setAiConnectionError(null);
    void refreshPreflight(() => cancelled).catch((preflightError: unknown) => {
      if (!cancelled) {
        setError(preflightErrorMessage(preflightError));
      }
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => {
      cancelled = true;
      cancelInputCheck();
      observation.generation += 1;
      observation.controller?.abort();
      observation.controller = null;
    };
  }, [cancelInputCheck, open, refreshPreflight, resetSource, setError, setMessage]);

  const observeAsr = async (prepare: boolean) => {
    if (busy || asrObservation.current.controller) return;
    const generation = ++asrObservation.current.generation;
    const controller = new AbortController();
    asrObservation.current.controller = controller;
    setAsrPreparing(prepare);
    setAsrChecking(!prepare);
    if (prepare) setAsrPreparationError(null);
    try {
      let prepareError: string | null = null;
      if (prepare) {
        try { await prepareLocalAsrRefiner(controller.signal); }
        catch (error) { prepareError = error instanceof Error ? error.message : "离线识别准备失败，请重新检查识别状态。"; }
      }
      if (controller.signal.aborted) return;
      const [actual, capability] = await Promise.all([
        fetchAsrRuntimeStatus(controller.signal),
        correctionMode === "local_and_llm"
          ? fetchMeetingCorrectionCapability(correctionMode, controller.signal)
          : Promise.resolve(null),
      ]);
      if (!controller.signal.aborted && generation === asrObservation.current.generation) {
        setAsrRuntime(actual);
        if (correctionMode === "local_and_llm") {
          setCorrectionCapability(capability?.requestedMode === correctionMode ? capability : null);
        }
        setAsrPreparationError(prepareError);
      }
    } catch (error) {
      if (!controller.signal.aborted && generation === asrObservation.current.generation) {
        setAsrPreparationError(error instanceof Error ? error.message : "离线识别准备失败，请重新准备。");
      }
    } finally {
      if (generation === asrObservation.current.generation) {
        asrObservation.current.controller = null;
        setAsrPreparing(false);
        setAsrChecking(false);
      }
    }
  };

  const copyNotice = async () => {
    try {
      await navigator.clipboard.writeText(MEETING_NOTICE);
      setMessage("会议告知文案已复制");
    } catch {
      setError("无法复制会议告知文案");
    }
  };

  const connectAi = async () => {
    if (aiConnectionState === "connecting" || busy) return;
    const invoke = resolveTauriInvoke();
    if (!invoke) return;
    setAiConnectionState("connecting");
    setAiConnectionError(null);
    setError(null);
    setMessage(null);
    try {
      const response = await operationWithTimeout(
        () => invoke<ProviderConfigSyncResponse>("provider_config_sync"),
        NATIVE_CAPTURE_REQUEST_TIMEOUT_MS,
        () => new Error("AI 配置连接超时，请重试"),
      );
      if (response.command_status !== "ok" || response.runtime_synced !== true) {
        throw new Error(response.errors?.filter(Boolean).join("；") || "AI 配置连接失败");
      }
      const refreshedProviders = await refreshPreflight();
      if (refreshedProviders?.runtime_synced !== true) {
        throw new Error("AI 已同步，但后端尚未确认配置，请重试");
      }
      setAiConnectionState("idle");
      setMessage(generalModelStatus(refreshedProviders) ?? (refreshedProviders.probe_status === "succeeded"
        && refreshedProviders.operational === true
        && refreshedProviders.realtime_ready === true
        ? "AI 已连接，Provider 单次探测通过；实时稳定性待验收"
        : refreshedProviders.probe_status === "succeeded"
          && refreshedProviders.operational === true
          && refreshedProviders.realtime_ready === false
          ? "AI 已连接，但单次探测超过实时窗口"
          : refreshedProviders.probe_status === "succeeded"
            ? "AI 已连接，实时性待确认"
            : "AI 运行时已同步"));
    } catch (connectionError) {
      setAiConnectionState("error");
      setAiConnectionError(connectionError instanceof Error ? connectionError.message : "AI 配置连接失败");
    }
  };

  const submit = async () => {
    if (busy || preview.checking || !sourceReady || startBlockers.length > 0) return;
    finishProbe();
    setError(null);
    try {
      const preparation: MeetingPreparationInput = {
        ...(title.trim() ? { title: title.trim() } : {}),
        hotwords: [],
        ...device,
        ...(splitAudio ? { inputSource: "dual_track" as const } : {}),
        noticeAcknowledged: true,
        liveAnalysisProfile: initialLiveAnalysisProfile,
        correctionMode: resumeLockedMode ? initialCorrectionMode : correctionMode,
        ...(suggestionPolicy !== "low_frequency" ? { proactiveSuggestionPolicy: suggestionPolicy } : {}),
      };
      if (sharing) {
        await startShared(device.inputDeviceId, sound.webMode, preview.detach(), (capture) =>
          onStart(preparation, knowledgeApi ? knowledgeSelection : undefined, capture));
      } else if (knowledgeApi) await onStart(preparation, knowledgeSelection);
      else await onStart(preparation);
    } catch (startError) {
      setError(startError instanceof Error ? startError.message : "声音采集启动失败");
      if (sharing) document.getElementById("preflight-microphone")?.focus();
    }
  };
  const runtimeIssue = !loading && (storage?.allowed !== true || (!lazy && !localAsrAvailable));
  const startBlockers = [
    ...(liveAnalysisProfileLoading ? [{ id: "preflight-live-analysis-profile", label: "等待会议设置读取" }] : []),
    ...(liveAnalysisProfileError ? [{ id: "preflight-live-analysis-profile", label: "重新读取本场帮助方式" }] : []),
    ...(materialRecoveryPending ? [{ id: "preflight-runtime-status", label: "等待会前资料恢复" }] : []),
    ...(loading ? [{ id: "preflight-runtime-status", label: "等待本地服务检查" }] : []),
    ...(storage?.allowed !== true && !loading ? [{ id: "preflight-runtime-status", label: "确认本地存储可写" }] : []),
    ...(!lazy && !localAsrAvailable && !loading ? [{ id: "preflight-runtime-status", label: "恢复本地实时识别" }] : []),
    ...(localAsrAvailable && !realtimeProcessReady ? [{ id: "preflight-asr-preparation", label: "重新检查本地实时识别" }] : []),
    ...(needsLocalPreparation && (asrPreparing || asrChecking) ? [{ id: "preflight-asr-preparation", label: "等待识别准备检查" }] : []),
    ...(needsLocalPreparation && correctionChecking ? [{ id: "preflight-asr-preparation", label: "等待校对模式和资源检查" }] : []),
    ...(needsLocalPreparation && !correctionChecking && !correctionCapability && !loading ? [{ id: "preflight-asr-preparation", label: "重新检查校对模式和资源" }] : []),
    ...(needsLocalPreparation && asrPreparationBlocker(asrRuntime, correctionCapability) ? [{ id: "preflight-asr-preparation", label: "核对本地识别准备" }] : []),
    ...(!microphoneReady && !checkOnStart ? [{
      id: "preflight-microphone",
      label: inputCheck === "permission_denied"
        ? "允许麦克风权限并重新检查"
        : inputCheck === "checking"
            ? "等待麦克风检查完成"
            : "检查麦克风",
    }] : []),
    ...(inputSource === "system_audio" && systemAudioCheck !== "available"
      ? [{ id: "preflight-audio-source", label: "完成系统音频检查" }]
      : []),
    ...(inputSource === "dual_track" && !dualTrackAvailable
      ? [{ id: "preflight-audio-source", label: "确认双轨采集可用" }]
      : []),
    ...(!noticeAcknowledged ? [{ id: "preflight-consent", label: "确认已告知参会者" }] : []),
  ];

  // Use the latest consent, selected options and blockers after the async device check.
  useEffect(() => {
    if (!startAfterProbe.current || inputCheck === "checking") return;
    startAfterProbe.current = false;
    if (open && sourceReady && noticeAcknowledged && !busy && startBlockers.length === 0) void submit();
  });

  const focusBlocker = (id: string) => {
    const target = document.getElementById(id);
    const disclosure = target?.closest("details");
    if (disclosure) disclosure.open = true;
    target?.scrollIntoView({ block: "center", behavior: motionAwareScrollBehavior() });
    target?.focus({ preventScroll: true });
  };

  if (!open) return null;
  return (
    <div className="drawer-layer meeting-preflight-layer" role="presentation">
      <button className="drawer-scrim" aria-label="关闭会前检查" onClick={closeDialog} disabled={busy} />
      <section ref={dialogRef} tabIndex={-1} className="meeting-preflight-dialog launch-sheet" role="dialog" aria-modal="true" aria-labelledby="meeting-preflight-title">
        <header className="drawer-header">
          <h2 id="meeting-preflight-title">准备开始会议</h2>
          <button className="icon-button" type="button" onClick={closeDialog} disabled={busy} aria-label="关闭会前检查" title="关闭">
            <X size={18} />
          </button>
        </header>

        <div className="meeting-preflight-body">
          <div className="preflight-recording-setup" aria-label="录音准备">
            <PreflightSound {...sound} splitAudio={splitAudio} preview={preview} />
            {error ? <p className="inline-error" role="alert">{error}</p> : null}
            {inputSource === "microphone"
              && inputCheck === "error"
              && error?.includes("麦克风权限请求超时") ? (
              <p className="preflight-help" role="note">
                当前页面可能无法弹出麦克风授权。请改用本机浏览器重试，或通过「导入录音」转写已有文件。
              </p>
            ) : null}
            {message && !error ? <p className="inline-success" role="status">{message}</p> : null}
          </div>
          <label className="launch-title">
            <span className="launch-label">会议名称 <small>可选</small></span>
            <input value={title} onChange={event => setTitle(event.target.value)}
              placeholder="留空将按时间命名" maxLength={200} disabled={busy} />
          </label>
          {(knowledgeApi || materialsApi) && <section className="launch-materials" aria-label="关联项目与本场资料">
            <div className="launch-label"><FolderOpen size={16} />关联项目与本场资料 <small>可选</small></div>
            <div className="launch-project">
              {knowledgeApi && (existingKnowledge?.error ? <p role="alert" className="inline-error">{existingKnowledge.error}
                <button type="button" disabled={busy} onClick={existingKnowledge.retry}>重新读取资料范围</button>
              </p> : existingKnowledge && !existingKnowledge.ready ? <p role="status">正在读取会议资料范围…</p>
                : <KnowledgeScopePicker api={knowledgeApi} value={knowledgeSelection}
                  onChange={existingKnowledge?.change ?? setNewSelection} disabled={busy} compact />)}
              {materialsApi && <MeetingAttachments api={materialsApi} meetingId={materialSet?.meeting_id ?? existingKnowledge?.meetingId ?? null}
                materialSet={materialSet} onSetChange={onMaterialSetChange} onRecoveryPending={setMaterialRecoveryPending} preflight />}
            </div>
            {knowledgeSelection.projectId && !knowledgeSelection.folderId && knowledgeSelection.documentIds === null &&
              <ProjectBriefingCard projectId={knowledgeSelection.projectId} currentMeetingId={existingKnowledge?.meetingId} />}
          </section>}
          <div className="launch-notice">
            <label id="preflight-consent" tabIndex={-1} className="preflight-consent">
              <input
                type="checkbox"
                checked={noticeAcknowledged}
                onChange={(event) => setNoticeAcknowledged(event.target.checked)}
                disabled={busy}
              />
              <span>我已告知参会者并确认可以录音</span>
            </label>

            <details className="preflight-notice">
              <summary>录音告知文案</summary>
              <div className="meeting-notice-row">
                <ShieldCheck size={18} />
                <p>{MEETING_NOTICE}</p>
                <button className="icon-button icon-button--small" type="button" onClick={() => void copyNotice()} aria-label="复制会议告知文案" title="复制会议告知文案">
                  <Copy size={15} />
                </button>
              </div>
            </details>
          </div>
          <PreflightReadiness {...{ busy, loading, storage, providerStatus, nativeDesktop, aiConnectionState, connectAi,
            asrRuntime, localAsrAvailable, realtimeProcessReady, engineError, engineBusy, engineLabel, engineStatus,
            correctionCapability, correctionMode, correctionChecking, liveAnalysisProfileLocked, liveAnalysisProfileLoading,
            resumeLockedMode, asrPreparing, asrChecking, asrPreparationError, observeAsr }}
            engineReady={engine?.status === "ready"} retry={() => void run("prepare")}
            openIssues={runtimeIssue || inputIssue || Boolean(asrPreparationError)}
            selectCorrection={mode => {
              if (mode === "llm_only") {
                asrObservation.current.controller?.abort();
                setAsrPreparing(false);
                setAsrChecking(false);
              }
              setAsrPreparationError(null);
              setCorrectionMode(mode);
            }} />
          {(liveAnalysisProfileLoading || liveAnalysisProfileError) && <div id="preflight-live-analysis-profile" tabIndex={-1}>
            {liveAnalysisProfileLoading ? <p role="status">正在读取已有会议的设置，读取后才可继续录音。</p> : null}
            {liveAnalysisProfileError ? <div><p className="inline-error" role="alert">{liveAnalysisProfileError}</p>{onRetryLiveAnalysisProfile ? <button className="secondary-button" type="button" disabled={busy} onClick={onRetryLiveAnalysisProfile}>重新读取本场帮助方式</button> : null}</div> : null}
          </div>}
          {aiConnectionError ? <p className="inline-error" role="alert">{aiConnectionError}</p> : null}
        </div>

        <footer className="meeting-preflight-actions">
          {startBlockers.some(blocker => blocker.id !== "preflight-consent") ? (
            <div className="preflight-start-blockers" role="status" aria-label="开始会议前还需完成">
              {startBlockers.filter(blocker => blocker.id !== "preflight-consent").map((blocker) => (
                <button
                  key={`${blocker.id}:${blocker.label}`}
                  type="button"
                  aria-label={`定位缺项：${blocker.label}`}
                  onClick={() => focusBlocker(blocker.id)}
                >
                  {blocker.label}
                </button>
              ))}
            </div>
          ) : null}
          <div className="meeting-preflight-action-row">
            <button className="secondary-button" type="button" onClick={closeDialog} disabled={busy}>取消</button>
            <button
              className="primary-button"
              type="button"
              onClick={() => checkOnStart ? void checkInput(true) : void submit()}
              disabled={busy || preview.checking || startBlockers.length > 0}
            >
              {busy
                ? <LoaderCircle className="spin" size={16} />
                : inputSource === "dual_track"
                  ? <AudioLines size={16} />
                  : inputSource === "system_audio" || sound.webMode === "meeting_audio" ? <MonitorSpeaker size={16} /> : <Mic size={16} />}
              {requesting && !starting ? "等待共享声音" : busy ? "正在启动" : "开始会议"}
            </button>
          </div>
        </footer>
      </section>
    </div>
  );
}
