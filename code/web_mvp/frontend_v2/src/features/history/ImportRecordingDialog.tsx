import { Check, FileAudio, HardDrive, LoaderCircle, Upload, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { ImportReadiness, ImportRecordingResult, MeetingApi } from "../../api/client";
import { useModalDialog } from "../../components/useModalDialog";
import type { ImportJob, ImportJobStage } from "../../domain/events";

interface ImportRecordingDialogProps {
  open: boolean;
  onClose(): void;
  onImport(file: File, title: string, deferTranscription?: boolean): Promise<ImportRecordingResult>;
  readinessApi?: Pick<MeetingApi, "getImportReadiness">;
  onReadImportJob(meetingId: string): Promise<ImportJob | null>;
  onRetryImport(meetingId: string): Promise<ImportJob>;
  onOpenMeeting(meetingId: string): void;
}

const MAX_FILE_BYTES = 500 * 1024 * 1024;
const SUPPORTED_EXTENSIONS = ["wav", "mp3", "m4a", "aac", "flac", "mp4", "mov"];
const ACCEPTED_FILES = SUPPORTED_EXTENSIONS.map((extension) => `.${extension}`).join(",");

function formatFileSize(bytes: number): string {
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(bytes >= 100 * 1024 ** 2 ? 0 : 1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function extension(file: File): string {
  return file.name.split(".").pop()?.toLowerCase() ?? "";
}

function titleFromFilename(filename: string): string {
  return filename.replace(/\.[^.]+$/, "").trim().slice(0, 200) || "录音导入";
}

function friendlyImportError(error: unknown): string {
  const message = error instanceof Error ? error.message : "录音导入失败";
  if (/offline batch path|funasr.*not ready|component.*not installed/i.test(message)) {
    return "本地文件转写组件未安装或尚未就绪，请先完成本地转写组件安装后重试。";
  }
  if (/format|decode|ffmpeg|codec|无法转换|无法解析/i.test(message)) {
    return "录音格式无法解析，请确认文件未损坏，并改用 WAV、MP3、M4A、AAC、FLAC、MP4 或 MOV。";
  }
  if (/timeout|超时/i.test(message)) return "本地转写超时，原文件未丢失，可以稍后重试。";
  if (/503|persistent data|directory|disk|空间/i.test(message)) return "本地会议服务或存储暂不可用，请检查服务状态和磁盘空间。";
  return message;
}

const stages: Array<{ stage: ImportJobStage; label: string }> = [
  { stage: "reading", label: "读取文件" },
  { stage: "normalizing", label: "标准化转换" },
  { stage: "transcribing", label: "本地中文转写" },
  { stage: "correcting", label: "文字校正" },
  { stage: "reviewing", label: "会后整理" },
];

function activeStageIndex(stage: ImportJobStage | undefined): number {
  if (stage === "completed") return stages.length;
  return Math.max(0, stages.findIndex((item) => item.stage === stage));
}

export function ImportRecordingDialog({
  open,
  onClose,
  onImport,
  onReadImportJob,
  onRetryImport,
  onOpenMeeting,
  readinessApi,
}: ImportRecordingDialogProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ImportRecordingResult | null>(null);
  const dialogRef = useModalDialog(open, onClose, busy);

  const meetingId = result?.meetingId;
  const jobStatus = result?.job?.status;
  const [readiness, setReadiness] = useState<ImportReadiness | null>(null);
  const [checkNumber, setCheckNumber] = useState(0);
  useEffect(() => {
    if (!open || result || !readinessApi?.getImportReadiness) return;
    const controller = new AbortController();
    setReadiness(null);
    const unavailable: ImportReadiness = { state: "unknown", message: "暂时无法检查本机文件转写能力。可以继续导入，或先保存原件。" };
    const timer = window.setTimeout(() => { controller.abort(); setReadiness(unavailable); }, 5_000);
    void readinessApi.getImportReadiness(file ? extension(file) : "wav", controller.signal).then((next) => {
      if (!controller.signal.aborted) setReadiness(next);
    }).catch(() => { if (!controller.signal.aborted) setReadiness(unavailable); })
      .finally(() => window.clearTimeout(timer));
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [open, file, readinessApi, checkNumber, result]);
  useEffect(() => {
    if (!open || !meetingId || !jobStatus || ["deferred", "succeeded", "failed", "cancelled"].includes(jobStatus)) return;
    let disposed = false;
    const read = async () => {
      try {
        const job = await onReadImportJob(meetingId);
        if (!disposed && job) setResult((current) => current ? { ...current, job } : current);
      } catch (readError) {
        if (!disposed) setError(friendlyImportError(readError));
      }
    };
    void read();
    const timer = window.setInterval(() => void read(), 2_000);
    return () => {
      disposed = true;
      window.clearInterval(timer);
    };
  }, [jobStatus, meetingId, onReadImportJob, open]);

  if (!open) return null;

  const chooseFile = (nextFile: File | undefined) => {
    if (!nextFile) return;
    setResult(null);
    setError(null);
    if (!SUPPORTED_EXTENSIONS.includes(extension(nextFile))) {
      setFile(null);
      setError("暂不支持此格式，请选择 WAV、MP3、M4A、AAC、FLAC、MP4 或 MOV。");
      return;
    }
    if (nextFile.size <= 0) {
      setFile(null);
      setError("录音文件为空");
      return;
    }
    if (nextFile.size > MAX_FILE_BYTES) {
      setFile(null);
      setError("文件超过 500MB 限制，请缩短录音或分段导入。");
      return;
    }
    setFile(nextFile);
    setTitle(titleFromFilename(nextFile.name));
  };

  const submit = async (deferTranscription = false) => {
    if (!file || busy) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const meetingTitle = title.trim() || titleFromFilename(file.name);
      const imported = deferTranscription ? await onImport(file, meetingTitle, true) : await onImport(file, meetingTitle);
      setResult(imported);
      const backgroundActive = imported.job && !["deferred", "succeeded", "failed", "cancelled"].includes(imported.job.status);
      if (imported.meetingId && !backgroundActive) onOpenMeeting(imported.meetingId);
    } catch (importError) {
      setError(friendlyImportError(importError));
    } finally {
      setBusy(false);
    }
  };

  const progress = result?.job?.progress;
  const currentStage = activeStageIndex(result?.job?.stage);
  const stopped = result?.job?.status === "failed" || result?.job?.status === "cancelled";
  const retry = async () => {
    if (!result?.meetingId || busy) return;
    setBusy(true);
    setError(null);
    try {
      const job = await onRetryImport(result.meetingId);
      setResult((current) => current ? { ...current, job } : current);
    } catch (retryError) {
      setError(friendlyImportError(retryError));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="drawer-layer import-recording-layer" role="presentation">
      <button
        className="drawer-scrim"
        type="button"
        aria-label="关闭录音导入"
        onClick={onClose}
        disabled={busy}
      />
      <section
        ref={dialogRef}
        className="import-recording-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="import-recording-title"
        aria-busy={busy}
        tabIndex={-1}
      >
        <header className="drawer-header">
          <h2 id="import-recording-title">导入录音</h2>
          <button
            className="icon-button"
            type="button"
            onClick={onClose}
            aria-label="关闭录音导入"
            title="关闭"
            disabled={busy}
          >
            <X size={18} />
          </button>
        </header>

        <div className="import-recording-body">
          <div className="import-boundary-note">
            <HardDrive size={18} />
            <p>录音仅在本机转写，不上传音频。</p>
          </div>

          {busy || result?.job ? (
            <ol className="import-stage-list" aria-label="录音导入进度">
              {stages.map(({ stage, label }, index) => (
                <li
                  key={stage}
                  className={result?.job
                    ? index < currentStage ? "is-complete" : index === currentStage ? "is-active" : ""
                    : index === 0 ? "is-active" : ""}
                >
                  <span>{index + 1}</span>{label}
                </li>
              ))}
            </ol>
          ) : null}

          <button
            className="import-drop-zone"
            type="button"
            onClick={() => inputRef.current?.click()}
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              chooseFile(event.dataTransfer.files[0]);
            }}
            disabled={busy}
          >
            <Upload size={22} />
            <strong>{file ? "更换录音文件" : "选择或拖入录音文件"}</strong>
            <span>WAV、MP3、M4A、AAC、FLAC、MP4、MOV · 最大 500MB</span>
          </button>
          <input
            ref={inputRef}
            className="sr-only"
            type="file"
            tabIndex={-1}
            accept={ACCEPTED_FILES}
            onChange={(event) => chooseFile(event.target.files?.[0])}
            aria-label="选择要导入的录音文件"
          />

          {file ? (
            <div className="import-file-summary">
              <FileAudio size={18} />
              <div><strong>{file.name}</strong><span>{formatFileSize(file.size)}</span></div>
              <Check size={17} />
            </div>
          ) : null}

          {file ? (
            <label className="import-title-field">
              <span>会议名称</span>
              <input value={title} onChange={(event) => setTitle(event.target.value)} maxLength={200} disabled={busy} />
            </label>
          ) : null}
          {(file || readiness?.reason === "sherpa_model_missing") && !result && readinessApi?.getImportReadiness && <div className="import-file-readiness">
            <p role="status">{readiness?.message ?? "正在检查本机录音转写能力…"}</p>
            {readiness && readiness.state !== "ready" && <button type="button" className="secondary-button" disabled={busy} onClick={() => setCheckNumber((n) => n + 1)}>重新检查文件转写</button>}
          </div>}

          {busy ? (
            <div className="import-progress" role="status">
              <LoaderCircle className="spin" size={17} />
              <div><strong>正在提交录音</strong><span>提交后可关闭窗口，处理会继续进行。</span></div>
            </div>
          ) : null}
          {result?.job?.status === "deferred" ? <p role="status">原件已保存，等待转写。可从这场会议开始处理。</p> : result?.job ? (
            <div className="import-progress import-progress--ready" role="status">
              {stopped
                ? <FileAudio size={17} />
                : result.job.status === "succeeded" ? <Check size={17} /> : <LoaderCircle className="spin" size={17} />}
              <div>
                <strong>
                  {result.job.status === "succeeded"
                    ? "录音导入完成"
                    : stopped
                      ? "录音导入需要处理"
                      : `${stages[currentStage]?.label ?? "准备处理"}${typeof progress === "number" ? ` · ${Math.round(progress)}%` : ""}`}
                </strong>
                <span>
                  {result.job.errorMessage
                    || (result.job.status === "succeeded"
                      ? "会议内容已保存。"
                      : stopped ? "本次导入已停止。可打开会议查看原文件和恢复选项。" : "后台任务会继续运行，关闭窗口不会中断处理。")}
                </span>
              </div>
            </div>
          ) : null}
          {error ? <p className="inline-error" role="alert">{error}</p> : null}
        </div>

        <footer className="import-recording-actions">
          <button className="secondary-button" type="button" onClick={onClose} disabled={busy}>
            {result?.job ? "返回会议列表" : "取消"}
          </button>
          {result?.meetingId ? (
            <>
              {result.job?.retryable && ["failed", "cancelled"].includes(result.job.status) ? (
                <button className="secondary-button" type="button" onClick={() => void retry()} disabled={busy}>
                  {busy ? <LoaderCircle className="spin" size={16} /> : null}
                  重试导入
                </button>
              ) : null}
              <button className="primary-button" type="button" onClick={() => onOpenMeeting(result.meetingId!)}>打开会议</button>
            </>
          ) : (
            <>
              {file && readinessApi?.getImportReadiness && readiness?.state !== "ready" && (
                <button className="secondary-button" type="button" onClick={() => void submit(true)} disabled={busy}>保存原件，稍后转写</button>
              )}
              <button className="primary-button" type="button" onClick={() => void submit()} disabled={!file || busy || readiness?.reason === "sherpa_model_missing"}>
                {busy ? <LoaderCircle className="spin" size={16} /> : <Upload size={16} />}
                {busy ? "正在导入" : "开始导入"}
              </button>
            </>
          )}
        </footer>
      </section>
    </div>
  );
}
