import { AlertCircle, Check, CircleEllipsis, LoaderCircle, RotateCcw } from "lucide-react";
import type { ReviewJobKind } from "../../domain/events";

interface ProgressStep {
  kind: ReviewJobKind;
  label: string;
  tone: string;
  hint?: string;
  retryLabel?: string;
  retrying?: boolean;
}
interface ProgressProps {
  completed: number;
  audio: { tone: string; label: string };
  text: string;
  saved: boolean;
  hasText: boolean;
  steps: ProgressStep[];
  onRetry(kind: ReviewJobKind): Promise<void>;
}

function StatusIcon({ tone }: { tone: string }) {
  const Icon = tone === "success" ? Check : tone === "error" || tone === "warning" ? AlertCircle : CircleEllipsis;
  return <Icon size={15} aria-hidden />;
}

export function ReviewProgress({ completed, audio, text, saved, hasText, steps, onRetry }: ProgressProps) {
  const ready = completed === 100 && audio.tone === "success";
  const savedOnly = !hasText && audio.tone === "success";
  const noSpeech = savedOnly || (!hasText && audio.tone === "warning");
  if (ready) return (
    <section className="review-complete-line" aria-label="会议整理进度">
      <Check size={16} aria-hidden />
      <strong>整理完成</strong>
      <span aria-label="录音整理状态">{audio.label}</span>
      <span>{text}</span>
    </section>
  );
  return (
    <section className="review-progress" aria-label="会议整理进度">
      <div className="review-progress-summary">
        <span className="review-progress-ring">{savedOnly ? "仅有录音" : noSpeech ? "待核对" : `${completed}%`}</span>
        <strong>{savedOnly ? "已保存录音，未识别到有效发言" : "整理进度"}</strong>
      </div>
      <div className={`review-progress-item review-progress-item--${saved ? "success" : hasText ? "working" : "muted"}`}>
        <StatusIcon tone={saved ? "success" : "working"} /><span>{text}</span>
      </div>
      <div className={`review-progress-item review-progress-item--${audio.tone}`} aria-label="录音整理状态">
        <StatusIcon tone={audio.tone} /><span>{audio.label}</span>
      </div>
      {!noSpeech && steps.map((item) => (
        <div key={item.kind} className={`review-progress-item review-progress-item--${item.tone}`} title={item.hint}>
          <StatusIcon tone={item.tone} /><span>{item.label}</span>
          {item.retryLabel && (
            <button className="review-job-retry" type="button" onClick={() => void onRetry(item.kind)}
              disabled={item.retrying} aria-label={item.retryLabel} title={item.hint}>
              {item.retrying ? <LoaderCircle className="spin" size={13} /> : <RotateCcw size={13} />}
            </button>
          )}
        </div>
      ))}
    </section>
  );
}
