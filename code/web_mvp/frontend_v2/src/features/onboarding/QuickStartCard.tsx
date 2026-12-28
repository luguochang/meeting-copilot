import { ArrowUpRight, Check, ChevronDown, ChevronUp, LoaderCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { getModelCatalog } from "../../api/models";

const storageKey = "talktrace.quick-start.collapsed.v1";

function useModelReady() {
  const [ready, setReady] = useState<boolean | null>(null);
  useEffect(() => {
    let request: AbortController | undefined;
    let timer: number | undefined;
    const refresh = async () => {
      if (document.hidden) return;
      window.clearTimeout(timer);
      request?.abort();
      const controller = new AbortController();
      request = controller;
      const catalog = await getModelCatalog(controller.signal).catch(() => null);
      if (controller.signal.aborted) return;
      const status = catalog?.model.status;
      setReady(status ? status === "ready" : null);
      if (status && ["uploading", "downloading", "extracting", "verifying"].includes(status)) {
        timer = window.setTimeout(refresh, 2000);
      }
    };
    void refresh();
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      request?.abort();
      window.clearTimeout(timer);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, []);
  return ready;
}

type Props = {
  aiReady: boolean | null;
  hasMeeting: boolean | null;
  onModels?: () => void;
  onConfigure: () => void;
  onStart?: () => void;
};

export function QuickStartCard({ aiReady, hasMeeting, onModels, onConfigure, onStart }: Props) {
  const modelReady = useModelReady();
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem(storageKey) === "1"; } catch { return false; }
  });
  const [inspect, setInspect] = useState(false);
  const steps = [
    { done: modelReady, title: "安装本地语音模型", hint: "约 128 MB，免费录音转写", action: onModels },
    { done: aiReady, title: "配置 AI 服务（可选）", hint: "推荐 DeepSeek，不配置也能本地转写", action: onConfigure },
    { done: hasMeeting, title: "开始首场会议", hint: "会后可一键归档到项目", action: onStart },
  ];
  const completed = steps.filter(step => step.done).length;
  const finished = completed === steps.length;
  const expanded = !collapsed && (!finished || inspect);
  function toggle() {
    setInspect(finished && !expanded);
    setCollapsed(expanded);
    try { localStorage.setItem(storageKey, expanded ? "1" : "0"); } catch { /* Private browser. */ }
  }

  return <section className="quick-start" aria-label="快速上手">
    <button type="button" className="quick-start-toggle" aria-expanded={expanded} onClick={toggle}>
      <strong>3 步快速上手</strong>
      <span>{finished ? "已完成" : `已完成 ${completed} / 3`}</span>
      {expanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
    </button>
    {expanded && <ol>
      {steps.map(({ done, title, hint, action }, index) => (
        <li key={title}>
          <button type="button" onClick={action} disabled={!action} className="quick-start-step">
            <span className={done ? "step-index is-complete" : "step-index"}>
              {done ? <Check size={16} aria-label="已完成" /> : index + 1}
            </span>
            <span><strong>{title}</strong><small>{hint}</small></span>
            {done === null && !action ? <LoaderCircle className="spin" size={15} /> : <ArrowUpRight size={15} />}
          </button>
        </li>
      ))}
    </ol>}
  </section>;
}
