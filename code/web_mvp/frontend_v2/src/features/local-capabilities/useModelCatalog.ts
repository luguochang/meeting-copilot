import { useCallback, useEffect, useRef, useState } from "react";
import { getModelCatalog, getModelProgress, updateModel, type ModelAction, type ModelCatalog } from "../../api/models";

function running(status?: string) {
  return status === "uploading" || status === "downloading" || status === "extracting" || status === "verifying";
}

type Request = ModelAction | "load" | "poll";

export function useModelCatalog(syncEngine: (action: "status") => Promise<void>) {
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [pending, setPending] = useState<ModelAction | null>(null);
  const [failure, setFailure] = useState<{ action: Request; message: string } | null>(null);
  const [notice, setNotice] = useState("");
  const current = useRef<AbortController | null>(null);
  const downloading = running(catalog?.model.status);

  const run = useCallback(async (action: Request, value?: string | File) => {
    const observe = action === "poll" || action === "load";
    if (observe && current.current) return false;
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    const { signal } = controller;
    if (!observe) {
      setPending(action);
      setFailure(null);
      setNotice("");
    }
    try {
      if (action === "poll") {
        const progress = await getModelProgress(signal);
        if (signal.aborted) return false;
        if (running(progress.status)) {
          setCatalog((prev) => prev && { ...prev, model: { ...prev.model, ...progress } });
          return true;
        }
      } else if (action !== "load") {
        await updateModel(action, signal, value);
      }
      if (signal.aborted) return false;
      const next = await getModelCatalog(signal);
      if (signal.aborted) return false;
      setCatalog(next);
      if (next && action !== "load" && !running(next.model.status)) void syncEngine("status");
      if (action === "config") setNotice("已保存模型存储位置");
      return Boolean(next);
    } catch (error) {
      if (!signal.aborted) {
        setFailure({ action, message: error instanceof Error ? error.message : "无法读取本地模型状态，请刷新。" });
      }
      return false;
    } finally {
      if (current.current === controller) {
        current.current = null;
        if (!observe) setPending(null);
      }
    }
  }, [syncEngine]);

  useEffect(() => {
    void run("load");
    return () => {
      current.current?.abort();
      current.current = null;
    };
  }, [run]);

  useEffect(() => {
    if (!downloading || pending || failure?.action === "poll") return;
    const timer = window.setInterval(() => void run("poll"), 700);
    return () => window.clearInterval(timer);
  }, [downloading, pending, failure, run]);

  return { catalog, pending, downloading, failure, notice, run, clearFeedback: () => { setFailure(null); setNotice(""); } };
}
