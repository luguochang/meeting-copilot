import { CheckCircle2, CircleDashed, LoaderCircle } from "lucide-react";
import { engineNames, engineStatusLabel, type AsrEngine } from "../../api/asrEngine";
import type { useAsrEngine } from "./useAsrEngine";

export function RealtimeEngineRow({ state, installLabel, modelReady = false, thin = false }: {
  state: ReturnType<typeof useAsrEngine>; installLabel?: string | null; modelReady?: boolean; thin?: boolean;
}) {
  const { engine, busy, pending, actionError, unavailable, run } = state;
  if (!engine) return null;
  const showLegacy = !thin && engine.legacyFunasrVisible;
  const otherEngine = !showLegacy && (engine.actual ?? engine.requested) !== "sherpa_xasr_960";
  const available = !showLegacy && !otherEngine && modelReady && engine.status === "idle_unloaded" && !engine.released;
  const ready = (engine.status === "ready" || available) && !unavailable;
  const preparing = engine.status === "preparing";
  const switching = pending === "sherpa_xasr_960" || pending === "funasr_pytorch";
  const selected = switching ? pending : engine.pending ?? engine.requested;
  const label = switching ? "切换中" : pending === "release" ? "正在释放" : unavailable ? "状态未知" : (!ready && installLabel) || (available ? "已就绪" : engineStatusLabel(engine));
  const current = otherEngine ? "当前本地引擎" : engineNames[engine.actual ?? engine.requested];
  const failure = !installLabel && engine.status === "failed" &&
    (showLegacy ? engine.message || "请检查本地模型，或切换语音引擎。" : "请检查上方轻量语音模型。");
  const hint = switching ? `正在准备 ${engineNames[pending]}，请稍候。`
    : otherEngine ? "上方轻量模型就绪后，点击「一键启用」切换。"
    : showLegacy && engine.pending ? `本场使用 ${current}，下一场切换到 ${engineNames[engine.pending]}。`
    : engine.inUse ? !showLegacy ? "正在为本场会议实时转写。" : `本场已锁定 ${current}，更改将在下一场生效。`
    : !ready && installLabel ? !showLegacy ? "请先完成上方轻量模型安装。" : "请先完成上方轻量模型安装，或选择已安装的兼容引擎。"
      : "准备会议时自动加载，空闲后自动释放。";

  return (
    <article aria-label="实时转写">
      {busy || preparing ? <LoaderCircle className="spin" size={20} aria-hidden="true" />
        : ready ? <CheckCircle2 size={20} aria-hidden="true" /> : <CircleDashed size={20} aria-hidden="true" />}
      <div>
        <strong>实时转写 · {current} <b data-ready={ready && !busy} role="status">{label}</b></strong>
        {actionError || unavailable || failure
          ? <span role="alert">{actionError || (unavailable ? "语音服务暂不可用，正在重新检查。" : failure)}</span>
          : <span>{hint}</span>}
      </div>
      {(showLegacy || engine.running) && <section className="capability-import-actions" aria-label="语音引擎管理">
        {showLegacy && <select aria-label="实时语音引擎" value={selected} disabled={busy || preparing || unavailable}
          onChange={(event) => void run(event.target.value as AsrEngine)}>
          <option value="sherpa_xasr_960">X-ASR 960 ms · 轻量推荐</option>
          <option value="funasr_pytorch">FunASR · 兼容模式</option>
        </select>}
        <button className="secondary-button" type="button"
          disabled={busy || preparing || !engine.running || engine.inUse || unavailable}
          title={engine.inUse ? "会议中无法释放语音模型" : "立即释放语音模型"}
          onClick={() => void run("release")}>立即释放</button>
      </section>}
    </article>
  );
}
