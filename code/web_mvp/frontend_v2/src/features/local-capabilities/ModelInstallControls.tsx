import { Copy, Download, LoaderCircle, Upload } from "lucide-react";
import { useRef, useState } from "react";
import type { DownloadLink, ModelSource } from "../../api/models";
import type { useModelCatalog } from "./useModelCatalog";

type State = ReturnType<typeof useModelCatalog>;

const sourceNames = {
  site_mirror: "主站加速",
  official_github: "GitHub 官方",
  local_archive: "本地模型包",
};

function ManualLinks({ sources }: { sources: DownloadLink[] }) {
  const [message, setMessage] = useState("");
  async function copy(link: DownloadLink) {
    try {
      await navigator.clipboard.writeText(link.url);
      setMessage(`已复制${sourceNames[link.id]}地址`);
    } catch {
      setMessage("无法访问剪贴板，请手动复制上方地址。");
    }
  }
  if (!sources.length) return null;
  return <details className="model-manual">
    <summary>手动下载地址</summary>
    {sources.map(link => <div key={link.id}>
      <strong>{sourceNames[link.id]}地址</strong>
      <button type="button" className="secondary-button compact-button" onClick={() => void copy(link)}
        aria-label={`复制${sourceNames[link.id]}地址`}><Copy size={13} aria-hidden />复制</button>
      <a href={link.url} target="_blank" rel="noopener noreferrer">{link.url}</a>
    </div>)}
    {message && <p role="status">{message}</p>}
  </details>;
}

export function ModelInstallControls({ state, disabled }: { state: State; disabled: boolean }) {
  const [source, selectSource] = useState<ModelSource>("auto");
  const fileInput = useRef<HTMLInputElement>(null);
  const { catalog, downloading, failure, pending, run } = state;
  if (!catalog) return null;
  const model = catalog.model;
  const size = Math.round(model.download_bytes / 1048576);
  const downloadLabel = size > 0 ? `一键下载（约 ${size} MB）` : "一键下载";
  const local = pending === "import" || (downloading && model.current_source === "local_archive");
  const failed = model.status === "failed" || failure?.action === "download" || failure?.action === "poll";
  return <>
    {model.status !== "ready" && !downloading && <div className="model-install-controls">
      <label>下载源
        <select aria-label="模型下载源" disabled={disabled} value={source}
          onChange={event => selectSource(event.currentTarget.value === "official_github" ? "official_github" : "auto")}>
          <option value="auto">自动（主站加速优先，失败自动回退官方）</option>
          <option value="official_github">仅 GitHub 官方源</option>
        </select>
      </label>
      <div className="model-install-actions">
        <button type="button" disabled={disabled} className="primary-button" onClick={() => void run("download", source)}>
          {pending === "download" ? <LoaderCircle size={16} aria-hidden className="spin" /> : <Download size={16} aria-hidden />}
          {model.status === "not_installed" ? downloadLabel : "重新下载"}
        </button>
        <button type="button" disabled={disabled} className="secondary-button" onClick={() => fileInput.current?.click()}>
          {local ? <LoaderCircle size={16} aria-hidden className="spin" /> : <Upload size={16} aria-hidden />}
          导入本地模型包
        </button>
        <input ref={fileInput} hidden type="file" accept=".tar.bz2,.tar.gz,.zip" aria-label="导入本地模型包"
          disabled={disabled} onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) void run("import", file);
          }} />
      </div>
    </div>}
    {local && <p role="status">正在导入并校验本地模型包，请保持页面打开。</p>}
    {downloading && model.current_source && !local && <p role="status">当前下载源 · {sourceNames[model.current_source]}</p>}
    {model.fallback_reason && <p className="model-source-feedback">已回退至官方源 · {model.fallback_reason}</p>}
    {failed && !pending && <p>可切换官方源重试，或下载压缩包后点击「导入本地模型包」。</p>}
    {model.status !== "ready" && <ManualLinks sources={model.sources} />}
  </>;
}
