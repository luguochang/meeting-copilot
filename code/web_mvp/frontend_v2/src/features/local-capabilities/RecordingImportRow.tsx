import { CheckCircle2, CircleDashed, LoaderCircle } from "lucide-react";
import { useEffect, useState } from "react";
import type { ImportReadiness, MeetingApi } from "../../api/client";

type Checks = { wav: ImportReadiness; mp3: ImportReadiness };
type Props = { api: Pick<MeetingApi, "getImportReadiness">; installLabel: string | null };

export function RecordingImportRow({ api, installLabel }: Props) {
  const [checks, setChecks] = useState<Checks | null>(null);
  const [checking, setChecking] = useState(false);
  useEffect(() => {
    setChecks(null);
    if (installLabel || !api.getImportReadiness) return;
    const controller = new AbortController();
    const { signal } = controller;
    setChecking(true);
    const timer = window.setTimeout(() => { controller.abort(); setChecking(false); }, 10000);
    const probe = (extension: string) => api.getImportReadiness!(extension, signal)
      .catch((): ImportReadiness => ({ state: "unknown", message: "无法检查文件转写能力，请刷新页面重试。" }));
    void Promise.all([probe("wav"), probe("mp3")]).then(([wav, mp3]) => {
      if (!signal.aborted) {
        setChecks({ wav, mp3 });
        setChecking(false);
      }
      window.clearTimeout(timer);
    });
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [api, installLabel]);

  const pending = !installLabel && checking;
  const wav = !installLabel && checks?.wav.state === "ready";
  const mp3 = !installLabel && checks?.mp3.state === "ready";
  const state = installLabel || (pending ? "检查中" : wav ? mp3 ? "已就绪" : "WAV 可用"
    : checks?.wav.state === "unavailable" ? "未就绪" : "状态未知");
  const hint = installLabel ? "实时转写和导入录音共用同一个轻量模型。"
    : pending ? "正在检查本机音频解码能力…"
      : wav && mp3 ? "支持 WAV、MP3、M4A 等录音，音频保留在本机。"
        : wav && checks?.mp3.state === "unavailable" && /ffmpeg/i.test(checks.mp3.message)
          ? "导入 MP3 或 M4A 需要 FFmpeg，也可以先转成 WAV。"
        : (wav ? checks?.mp3 : checks?.wav)?.message || "无法确认导入状态，请刷新页面。";
  return <article aria-label="导入录音转写">
    {pending ? <LoaderCircle className="spin" size={20} aria-hidden />
      : wav ? <CheckCircle2 size={20} aria-hidden /> : <CircleDashed size={20} aria-hidden />}
    <div>
      <strong>导入录音转写 · X-ASR 960 ms <b role="status" data-ready={wav}>{state}</b></strong>
      <span>{hint}</span>
    </div>
  </article>;
}
