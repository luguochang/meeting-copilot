import { CheckCircle2, FolderOpen, LoaderCircle, RefreshCw, TriangleAlert, Waves } from "lucide-react";
import { ModelInstallControls } from "./ModelInstallControls";
import { useState } from "react";
import type { ModelCatalog, ModelProgress } from "../../api/models";
import type { useAsrEngine } from "./useAsrEngine";
import type { useModelCatalog } from "./useModelCatalog";

type State = ReturnType<typeof useModelCatalog>;
type Engine = ReturnType<typeof useAsrEngine>;

function size(bytes: number) {
  return bytes < 1048576 ? Math.round(bytes / 1024) + " KB" : (bytes / 1048576).toFixed(1) + " MB";
}

const labels: Record<ModelProgress["status"], string> = {
  not_installed: "未下载", uploading: "正在上传", downloading: "正在下载", verifying: "正在校验", extracting: "正在解压",
  ready: "已就绪", failed: "安装失败", cancelled: "已取消",
};

function Transfer({ model }: { model: ModelCatalog["model"] }) {
  const total = model.total_bytes || model.download_bytes;
  const percent = Math.floor(model.percent);
  return (
    <div className="model-transfer">
      <progress aria-label="轻量模型安装进度" max={100} value={percent} aria-valuenow={percent} />
      <p>
        <span>{percent}% · {size(model.downloaded_bytes)} / {total ? size(total) : "大小未知"}</span>
        {model.speed_bps > 0 && model.status === "downloading" && <span>{size(model.speed_bps)}/s</span>}
      </p>
    </div>
  );
}

interface LocationProps {
  state: State;
  engine: Engine;
  draft: string | null;
  edit: (draft: string | null) => void;
}

function LocationCard({ state, engine, draft, edit }: LocationProps) {
  const { catalog, downloading, pending, failure, notice, run, clearFeedback } = state;
  if (!catalog) return null;
  const locked = catalog.models_dir_locked;
  const disabled = downloading || !!pending || engine.busy || !!engine.engine?.inUse;
  const info = locked ? "存储位置由环境变量指定。"
    : engine.engine?.inUse ? "会议期间无法修改模型目录。"
    : downloading ? "请在安装完成或取消后修改目录。"
    : "路径支持中文和空格。已有模型会自动校验，原文件保留在原目录。";
  return (
    <section className="model-card" aria-labelledby="model-location-title">
      <div className="model-card-heading">
        <FolderOpen size={19} aria-hidden="true" />
        <h2 id="model-location-title">模型存储位置</h2>
        {draft === null && !locked && <button type="button" className="secondary-button compact-button"
          disabled={disabled} onClick={() => { clearFeedback(); edit(catalog.models_dir); }}>修改目录</button>}
      </div>
      {draft === null ? <p className="model-path" dir="auto">{catalog.models_dir}</p> : (
        <form className="model-location-form" onSubmit={async (event) => {
          event.preventDefault();
          if (!disabled && draft.trim() && await run("config", draft.trim())) edit(null);
        }}>
          <input autoFocus aria-label="模型存储位置" spellCheck={false} value={draft}
            readOnly={disabled} onChange={(event) => { clearFeedback(); edit(event.target.value); }} />
          <button className="secondary-button compact-button" type="button" disabled={!!pending}
            onClick={() => { clearFeedback(); edit(null); }}>取消</button>
          <button className="primary-button compact-button" type="submit" disabled={disabled || !draft.trim()}>
            {pending === "config" ? "校验中" : "保存目录"}
          </button>
        </form>
      )}
      {failure?.action === "config" ? <p className="model-alert" role="alert">{failure.message}</p>
        : notice ? <p className="model-success" role="status">{notice}</p> : <p>{info}</p>}
    </section>
  );
}

function ModelError({ state }: { state: State }) {
  const { failure, pending, run } = state;
  if (!failure || failure.action === "config") return null;
  return (
    <div className="model-alert" role="alert">
      <span>{failure.message}</span>
      <button type="button" className="secondary-button compact-button" disabled={!!pending}
        onClick={() => void run("refresh")}><RefreshCw size={14} aria-hidden="true" />刷新模型状态</button>
    </div>
  );
}

export function ModelManagerPanel({ state, engine }: { state: State; engine: Engine }) {
  const [draft, edit] = useState<string | null>(null);
  const { catalog, downloading, pending, failure, run } = state;
  if (!catalog) return failure ? <div className="model-card"><ModelError state={state} /></div> : null;
  const model = catalog.model;
  const ready = model.status === "ready";
  const selected = (engine.engine?.requested ?? catalog.selected_engine) === "sherpa_xasr_960";
  const loaded = engine.engine ? engine.engine.actual : catalog.active_engine;
  const active = ready && !engine.unavailable && loaded === "sherpa_xasr_960";
  const disabled = !!pending || engine.busy || (!downloading && draft !== null) ||
    (ready && engine.engine?.status === "preparing");
  const action = downloading ? "cancel" : "activate";
  const actionLabel = downloading ? "取消下载" : "一键启用";
  const error = model.status === "failed" ? model.error || "安装未完成，请重新下载。" : "";
  const hint = active ? "已启用，无需重启即可开始会议。"
    : ready && selected && !engine.unavailable && engine.engine?.status !== "failed"
      ? "开会时自动加载，无需重启即可开始会议。"
    : ready ? "启用后即可在本机实时转写。"
    : "本地免费转写，支持中文、中英混说和自动标点。";
  return (
    <div className="model-cards">
      <section className="model-card" aria-labelledby="model-install-title">
        <div className="model-card-heading">
          <Waves size={19} aria-hidden="true" />
          <h2 id="model-install-title">轻量语音模型</h2>
          <span className="model-state" data-state={model.status} role="status">
            {ready && <CheckCircle2 size={14} aria-hidden="true" />}
            {downloading && <LoaderCircle className="spin" size={14} aria-hidden="true" />}
            {labels[model.status]}{ready && " · 占用 " + size(model.used_bytes)}
          </span>
        </div>
        <div className="model-card-content">
          <div>
            <strong>X-ASR 960ms INT8</strong>
            {!ready && !downloading && model.download_bytes > 0 && <span> · 下载约 {Math.round(model.download_bytes / 1048576)} MB</span>}
            {downloading ? <Transfer model={model} /> : error
              ? <p role="alert" className="model-alert"><TriangleAlert size={15} aria-hidden="true" />{error}</p>
              : <p>{hint}</p>}
          </div>
          {!active && (ready || (downloading && model.current_source !== "local_archive")) && (
            <button type="button" className={downloading ? "secondary-button" : "primary-button"}
              disabled={disabled || (ready && !!engine.engine?.inUse)} onClick={() => void run(action)}>
              {pending === action && <LoaderCircle className="spin" size={16} aria-hidden="true" />}
              {actionLabel}
            </button>
          )}
        </div>
        <ModelInstallControls state={state} disabled={disabled} />
        <ModelError state={state} />
      </section>
      <LocationCard state={state} engine={engine} draft={draft} edit={edit} />
    </div>
  );
}
