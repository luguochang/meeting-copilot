import { CheckCircle2, FolderOpen, LoaderCircle, RefreshCw, TriangleAlert, Waves } from "lucide-react";
import { ModelInstallControls } from "./ModelInstallControls";
import { useState } from "react";
import "./modelManager.css";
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

function compactDirectory(path: string) {
  const parts = path.split(/[\\/]/).filter(Boolean);
  return parts.length > 3 ? "…/" + parts.slice(-2).join("/") : path;
}

function LocationCard({ state, engine, draft, edit }: LocationProps) {
  const { catalog, downloading, pending, failure, notice, run, clearFeedback } = state;
  if (!catalog) return null;
  const locked = catalog.models_dir_locked;
  const disabled = downloading || !!pending || engine.busy || !!engine.engine?.inUse;
  const info = locked ? "已由启动配置指定目录。"
    : engine.engine?.inUse ? "会议期间无法修改模型目录。"
    : downloading ? "请在安装完成或取消后修改目录。"
    : draft !== null ? "仅切换目录，原文件会保留。" : null;
  return (
    <section className="model-card" aria-labelledby="model-location-title">
      <div className="model-card-heading">
        <FolderOpen size={19} aria-hidden="true" />
        <h2 id="model-location-title">模型存储位置</h2>
        {draft === null && !locked && <button type="button" className="secondary-button compact-button"
          disabled={disabled} onClick={() => { clearFeedback(); edit(catalog.models_dir); }}>修改目录</button>}
      </div>
      {draft === null ? <p className="model-path" dir="auto" title={catalog.models_dir}>{compactDirectory(catalog.models_dir)}</p> : (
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
        : notice ? <p className="model-success" role="status">{notice}</p> : info && <p>{info}</p>}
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

function ModelStatus({ state, engine, disabled }: { state: State; engine: Engine; disabled: boolean }) {
  const { catalog, pending, downloading, run } = state;
  if (!catalog) return null;
  const model = catalog.model;
  const ready = model.status === "ready";
  const selected = (engine.engine?.requested ?? catalog.selected_engine) === "sherpa_xasr_960";
  const failed = selected && engine.engine?.status === "failed";
  const enabled = ready && selected && !engine.unavailable && !failed;
  const cancel = downloading && model.current_source !== "local_archive";
  const action = cancel ? "cancel" : "activate";
  const label = cancel ? "取消下载" : failed ? "重试启用" : "一键启用";

  return <div className="model-card-content">
    <div>
      <span className="model-edition">X-ASR 960ms INT8</span>
      {downloading ? <Transfer model={model} /> : model.status === "failed"
        ? <p role="alert" className="model-alert"><TriangleAlert size={15} aria-hidden="true" />
          {model.error || "安装未完成，请重新下载。"}</p>
        : enabled ? <p className="model-enabled" role="status"><CheckCircle2 size={16} aria-hidden />已启用（开会自动加载）</p>
        : !ready ? <p>支持中文、中英混说和自动标点。</p>
        : engine.unavailable ? <p>暂时无法确认启用状态。</p>
        : failed ? <p>加载失败，请重试。</p> : <p>启用后即可在本机实时转写。</p>}
    </div>
    {(cancel || (ready && !enabled && !engine.unavailable)) && (
      <button type="button" className="secondary-button"
        disabled={disabled || (ready && !!engine.engine?.inUse)} onClick={() => void run(action)}>
        {pending === action && <LoaderCircle className="spin" size={16} aria-hidden="true" />}
        {label}
      </button>
    )}
  </div>;
}

export function ModelManagerPanel({ state, engine }: { state: State; engine: Engine }) {
  const [draft, edit] = useState<string | null>(null);
  const { catalog, downloading, pending, failure } = state;
  if (!catalog) return failure ? <div className="model-card"><ModelError state={state} /></div> : null;
  const model = catalog.model;
  const ready = model.status === "ready";
  const disabled = !!pending || engine.busy || (!downloading && draft !== null)
    || (ready && engine.engine?.status === "preparing");
  return (
    <div className="model-cards">
      <section className="model-card" aria-labelledby="model-install-title">
        <div className="model-card-heading">
          <Waves size={19} aria-hidden="true" />
          <h2 id="model-install-title">轻量中文语音模型</h2>
          <span className="model-state" data-state={model.status} role="status">
            {downloading && <LoaderCircle className="spin" size={14} aria-hidden="true" />}
            {labels[model.status]}{ready && model.used_bytes > 0 && " · 占用 " + size(model.used_bytes)}
          </span>
        </div>
        <ModelStatus state={state} engine={engine} disabled={disabled} />
        <ModelInstallControls state={state} disabled={disabled} />
        <ModelError state={state} />
      </section>
      <LocationCard state={state} engine={engine} draft={draft} edit={edit} />
    </div>
  );
}
