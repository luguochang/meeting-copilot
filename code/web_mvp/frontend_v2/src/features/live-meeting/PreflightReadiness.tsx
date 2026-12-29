import { AlertTriangle, CheckCircle2, HardDrive, LoaderCircle } from "lucide-react";
import { asrPreparationBlocker, type AsrRuntimeStatus, type MeetingCorrectionCapability, type ProviderStatus } from "../../api/schema";
import type { MeetingCorrectionMode } from "../../domain/events";
import { formatBytes, generalModelStatus, type StoragePreflight } from "./preflightChecks";
import { useEffect, useRef } from "react";

interface Props {
  openIssues: boolean;
  busy: boolean;
  loading: boolean;
  storage: StoragePreflight | null;
  providerStatus: ProviderStatus | null;
  nativeDesktop: boolean;
  aiConnectionState: "idle" | "connecting" | "error";
  connectAi(): Promise<void>;
  asrRuntime: AsrRuntimeStatus | null;
  localAsrAvailable: boolean;
  realtimeProcessReady: boolean;
  engineError: string;
  engineBusy: boolean;
  engineLabel: string;
  engineStatus: string;
  engineReady: boolean;
  retry(): void;
  correctionCapability: MeetingCorrectionCapability | null;
  correctionMode: MeetingCorrectionMode;
  correctionChecking: boolean;
  liveAnalysisProfileLocked: boolean;
  liveAnalysisProfileLoading: boolean;
  resumeLockedMode: boolean;
  selectCorrection(mode: MeetingCorrectionMode): void;
  asrPreparing: boolean;
  asrChecking: boolean;
  asrPreparationError: string | null;
  observeAsr(prepare: boolean): Promise<void>;
}
const CORRECTION_MODE_LABELS: Record<MeetingCorrectionMode, string> = {
  local_and_llm: "本地精修", llm_only: "轻量转写",
};
function correctionFallbackReason(reason: string | null): string {
  if (reason === "asr_capacity_unavailable" || reason === "asr_resource_guard_triggered" || reason === "worker_out_of_memory") return "可用内存未达到本地精修要求";
  if (reason === "asr_resource_probe_failed") return "暂时无法确认本机可用内存";
  if (reason === "asr_cold_start_busy") return "另一个本地识别模型正在加载";
  if (reason?.includes("policy") || reason?.includes("disabled")) return "当前服务未启用本地精修";
  return "本地精修组件暂不可用";
}
function memoryAmount(bytes: number | null): string {
  return bytes === null ? "未取得数值" : `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
}
export function PreflightReadiness({
  openIssues, busy, loading, storage, providerStatus, nativeDesktop, aiConnectionState, connectAi,
  asrRuntime, localAsrAvailable, realtimeProcessReady, engineError, engineBusy, engineLabel, engineStatus,
  engineReady, retry, correctionCapability, correctionMode, correctionChecking, liveAnalysisProfileLocked,
  liveAnalysisProfileLoading, resumeLockedMode, selectCorrection, asrPreparing, asrChecking, asrPreparationError,
  observeAsr,
}: Props) {
  const legacyVisible = asrRuntime?.legacyFunasrVisible === true;
  const needsLocalPreparation = correctionMode === "local_and_llm";
  const lazy = asrRuntime?.lazyLoading === true;
  const details = useRef<HTMLDetailsElement>(null);
  const refinementIssue = needsLocalPreparation && !loading && !correctionChecking
    && (!correctionCapability || Boolean(asrPreparationBlocker(asrRuntime, correctionCapability))
      || (correctionCapability.requestedMode === "local_and_llm" && correctionCapability.effectiveMode === "llm_only"));
  useEffect(() => {
    if (details.current && (openIssues || refinementIssue)) details.current.open = true;
  }, [openIssues, refinementIssue]);
  const llmReady = providerStatus?.runtime_synced === true;
  const realtimeCircuitUnavailable = providerStatus?.realtime_circuit?.state === "open"
    || providerStatus?.realtime_circuit?.state === "half_open";
  const llmOperational = llmReady
    && !realtimeCircuitUnavailable
    && providerStatus?.probe_status === "succeeded"
    && providerStatus.operational === true;
  const llmRealtimeReady = llmOperational && providerStatus?.realtime_ready === true;
  const llmRealtimeSlow = llmOperational && providerStatus?.realtime_ready === false;
  const generalStatus = generalModelStatus(providerStatus);
  const connectionReady = generalStatus !== null ? providerStatus?.text_probe_status === "succeeded" : llmRealtimeReady;
  const llmStatusText = generalStatus ?? (realtimeCircuitUnavailable
    ? `${providerStatus?.model ?? "AI"} 实时通道连续失败，需重新测试连接；会议仍可录音和转写`
    : llmRealtimeReady
      ? `AI 已连接 · ${providerStatus?.model ?? "默认模型"}`
      : llmRealtimeSlow
      ? `AI 可连接，但实时教练延迟过高${providerStatus.probe_latency_ms !== null
        ? `（${providerStatus.probe_latency_ms}ms > ${providerStatus.realtime_cutoff_ms}ms）`
        : ""}，会议仍可录音和转写`
      : providerStatus?.probe_status === "failed" || providerStatus?.operational === false
        ? `${providerStatus.model ?? "AI"} 连接测试失败，会议仍可录音和转写`
        : llmReady
          ? `${providerStatus?.model ?? "AI"} 已连接，实时性待确认，会议仍可录音和转写`
          : providerStatus?.configured
            ? `${providerStatus.model ?? "AI"} 已保存，AI 待连接`
            : "AI 未配置，会议仍可录音和转写");
  const engineInfo = lazy ? engineLabel + " " + engineStatus
    : !localAsrAvailable || !realtimeProcessReady ? "语音识别待检查" : "本地识别就绪";
  const ai = connectionReady ? "AI 已连接" : llmReady ? "AI 已配置" : "AI 未连接";
  return <details id="preflight-runtime-status" ref={details} tabIndex={-1} className="launch-runtime">
    <summary>
      <span>运行详情</span>
      <small className={openIssues ? "is-warning" : ""}>
        {loading ? "检查中…" : !storage?.allowed ? "请检查存储" : engineInfo + " · " + ai}
      </small>
    </summary>
    <div className="launch-checks">
      {loading ? (
        <p className="preflight-loading" role="status"><LoaderCircle className="spin" size={17} />正在检查本地服务</p>
      ) : (
        <div className="preflight-status-list" aria-label="运行条件">
          <div className={storage?.allowed ? "preflight-status preflight-status--ready" : "preflight-status preflight-status--error"}>
            <HardDrive size={17} />
            <span>
              {storage?.allowed
                ? `本地可写 ${formatBytes(storage.writable_capacity_bytes)} · 本场预计 ${formatBytes(storage.estimated_meeting_bytes)}`
                : "本地空间不足或不可用"}
            </span>
          </div>
          <div className={localAsrAvailable ? "preflight-status preflight-status--ready" : "preflight-status preflight-status--error"}>
            {localAsrAvailable ? <CheckCircle2 size={17} /> : <AlertTriangle size={17} />}
            <span>{lazy ? `${engineLabel} · ${engineStatus}` : localAsrAvailable ? "本地中文实时识别可用" : "本地实时识别不可用"}</span>
          </div>
          <div className={connectionReady ? "preflight-status preflight-status--ready" : "preflight-status preflight-status--warning"}>
            {connectionReady ? <CheckCircle2 size={17} /> : <AlertTriangle size={17} />}
            <span>{llmStatusText}</span>
          </div>
        </div>
      )}

      {nativeDesktop && !loading && !llmReady ? (
        <button
          className="secondary-button"
          type="button"
          onClick={() => void connectAi()}
          disabled={busy || aiConnectionState === "connecting"}
        >
          {aiConnectionState === "connecting" ? <LoaderCircle className="spin" size={15} /> : null}
          {aiConnectionState === "connecting"
            ? "正在连接 AI"
            : aiConnectionState === "error"
              ? "重试连接 AI"
              : "连接 AI"}
        </button>
      ) : null}
      {!loading && <div id="preflight-asr-preparation" tabIndex={-1} aria-label="识别准备">
        {engineError && <>
          <p role="alert">{engineError} 仍可先录音，结束后再补转写。</p>
          <button className="secondary-button" type="button" disabled={busy || engineBusy} onClick={() => retry()}>重新加载语音引擎</button>
        </>}
        {legacyVisible && <div className="preflight-source-segmented preflight-correction-modes" role="radiogroup" aria-label="本场文字校对模式">
          {(["llm_only", "local_and_llm"] as const).map(mode =>
            <button key={mode} type="button" role="radio" aria-checked={correctionMode === mode}
              className={correctionMode === mode ? "is-selected" : ""}
              disabled={busy || liveAnalysisProfileLoading || liveAnalysisProfileLocked || (mode === "local_and_llm" && (asrPreparing || asrChecking))}
              onClick={() => selectCorrection(mode)}>{CORRECTION_MODE_LABELS[mode]}</button>)}
      </div>}
      {legacyVisible && liveAnalysisProfileLocked && <small>本场已有录音或会议文字，沿用已保存的校对模式。</small>}
      {resumeLockedMode ? <p>本场已有录音或会议文字，沿用已保存的转写设置。</p>
        : !legacyVisible ? <div className="preflight-correction-result">
          <p>本地轻量转写，原文会持续保存。</p>
          <p>{!correctionCapability ? "可在「AI 设置」中选择是否开启大模型校对。"
            : !correctionCapability.llmCorrection.enabled ? "大模型校对已关闭。"
            : !correctionCapability.llmCorrection.configured ? "要使用大模型校对，请先配置 AI 服务。"
            : "大模型校对已启用，原文先保存，再在后台校对。"}</p>
        </div>
        : !needsLocalPreparation && !correctionCapability ? <p>使用实时转写，原文会持续保存。</p>
        : correctionChecking ? <p role="status">正在检查本地精修资源…</p>
        : !correctionCapability ? <p role="alert">未取得校对模式和资源检查结果，请重新检查识别状态。</p>
        : <div className="preflight-correction-result">
          <p><strong>{correctionCapability.effectiveMode === "local_and_llm" && !correctionCapability.localRefinement.available ? "当前选择：" : "本场将使用："}{CORRECTION_MODE_LABELS[correctionCapability.effectiveMode]}</strong></p>
          {correctionCapability.requestedMode !== correctionCapability.effectiveMode && <p>{correctionFallbackReason(correctionCapability.fallbackReason)}；本场跳过本地精修，在线转写照常保存。</p>}
          {correctionCapability.effectiveMode === "local_and_llm" && !correctionCapability.localRefinement.available && <p role="alert">{correctionFallbackReason(correctionCapability.localRefinement.reason)}；请重新检查，或选择轻量转写。</p>}
          {correctionCapability.effectiveMode === "local_and_llm" && correctionCapability.localRefinement.recoveryRequired && <p>上次本地精修准备未完成，请点击重新准备。</p>}
          {correctionMode === "llm_only" && <p>保留本地在线转写，不加载离线精修模型。</p>}
          <p>{!correctionCapability.llmCorrection.enabled ? correctionCapability.effectiveMode === "llm_only" ? "大模型校对已关闭：本场仅保存在线识别原文。" : "大模型校对已关闭：保留本地识别文字，不进行大模型校对。"
            : !correctionCapability.llmCorrection.configured ? correctionCapability.effectiveMode === "llm_only" ? "大模型校对缺少配置：本场仅保存在线识别原文。请在设置中配置校对模型。" : "大模型校对缺少配置：可使用本地识别，不会自动进行大模型校对。请在设置中配置校对模型。"
            : `大模型校对已启用${providerStatus?.correction_model ? ` · ${providerStatus.correction_model}` : ""}：原文先保存，再在后台校对。`}</p>
          {needsLocalPreparation && <div className="preflight-memory-readout" aria-label="本机内存与本地精修门槛">
            <p>可用提交内存 {memoryAmount(correctionCapability.memory.commitAvailableBytes)} / 离线精修门槛 {memoryAmount(correctionCapability.memory.requiredCommitBytes)}</p>
            <p>可用物理内存 {memoryAmount(correctionCapability.memory.physicalAvailableBytes)} / 离线精修门槛 {memoryAmount(correctionCapability.memory.requiredPhysicalBytes)}{correctionCapability.memory.totalPhysicalBytes !== null ? `（总内存 ${memoryAmount(correctionCapability.memory.totalPhysicalBytes)}）` : ""}</p>
            {!correctionCapability.memory.checked && <small>资源检查未完成，请重新检查，或选择轻量转写。</small>}
            <small>这里是离线精修的保守启动余量，不是最低机器总内存。提交额度与空闲物理内存不同；开始时会复查，资源不足时改用轻量转写。</small>
          </div>}
        </div>}
      {asrPreparing || asrChecking ? <p>正在核对识别准备状态…</p>
        : !asrRuntime || asrRuntime.residentEnabled === null ? <p>识别准备状态未知；将沿用当前识别方式。</p>
        : asrRuntime.residentEnabled === false ? <p>当前识别方式无需提前准备</p>
        : <>
          {lazy ? !engineError && !engineReady && <p>可先开始录音，语音引擎就绪后会补转开头的内容。</p>
            : <p>{asrRuntime.onlineReady === true ? "实时识别进程已就绪" : asrRuntime.onlineReady === false ? "实时识别进程尚未就绪" : "实时识别进程准备状态未知"}</p>}
          {needsLocalPreparation && correctionCapability?.effectiveMode !== "llm_only" && <p>{asrRuntime.offlinePolicy === "online_only" ? "离线精修未启用"
            : asrRuntime.offlinePolicy === "on_demand" ? "离线精修将在首个正式段按需加载"
            : asrRuntime.offlinePolicy === "prewarm" ? asrRuntime.offlineReady === true ? "离线精修进程已就绪" : asrRuntime.offlineReady === false ? "离线精修进程尚未就绪" : "离线精修进程准备状态未知"
            : "离线精修方式待确认"}</p>}
        </>}
      {needsLocalPreparation && <p>此操作只准备本地识别，不会启动录音。</p>}
      {legacyVisible && correctionCapability?.effectiveMode === "local_and_llm" && correctionCapability.localRefinement.available && asrRuntime?.residentEnabled === true && asrRuntime.offlinePolicy === "prewarm" && <button type="button" className="button secondary-button" disabled={busy || asrPreparing || asrChecking || correctionChecking} onClick={() => void observeAsr(true)}>
        {asrPreparing ? "正在准备离线识别…" : asrPreparationError || correctionCapability.localRefinement.recoveryRequired ? "重新准备" : "准备离线识别"}
      </button>}
      {(needsLocalPreparation || !realtimeProcessReady) && <button type="button" className="button secondary-button" disabled={busy || asrPreparing || asrChecking || (needsLocalPreparation && correctionChecking)} onClick={() => void observeAsr(false)}>{asrChecking ? "正在检查识别状态…" : "重新检查识别状态"}</button>}
      {asrPreparationError && <p role="alert">{asrPreparationError}</p>}
      </div>}
    </div>
  </details>;
}
