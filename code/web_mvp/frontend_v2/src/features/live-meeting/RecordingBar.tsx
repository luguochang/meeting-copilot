import { lostAllInputs, type BrowserMicrophoneState } from "./useBrowserMicrophone";
import type { RuntimeIndicator } from "../../domain/events";
import "./recordingBar.css";

function sourceLabel(state: BrowserMicrophoneState) {
  if (!state.webAudioMode) return null;
  if (lostAllInputs(state)) return "收音已中断";
  if (state.micEnded) return "麦克风已断开，当前仅录制电脑声音";
  if (state.shareEnded) return "电脑声音共享已停止，当前继续录制麦克风";
  if (state.webAudioMode === "meeting_audio") return "仅电脑声音";
  return state.webAudioMode === "mic_and_meeting_audio" ? "麦克风 + 电脑声音" : "仅麦克风";
}

function VolumeMeter({ name, level, phase }: {
  name: string; level: number; phase: BrowserMicrophoneState["phase"];
}) {
  const current = phase === "recording" ? level : 0;
  const meter = Math.min(1, Math.max(0, current * 4.5));
  return (
    <span className="live-telemetry__item live-telemetry__meter"
      role="meter" aria-label={name} aria-valuemin={0} aria-valuemax={100}
      aria-valuenow={Math.round(meter * 100)}
      aria-valuetext={phase === "paused" ? "已暂停" : current >= 0.035 ? "检测到声音" : "当前较安静"}>
      <span className="live-telemetry__meter-track" aria-hidden="true">
        <span className="live-telemetry__meter-fill" style={{ transform: `scaleX(${meter})` }} />
      </span>
    </span>
  );
}

function SourceMeters({ input }: { input: BrowserMicrophoneState }) {
  const levels = input.sourceLevels;
  if (input.webAudioMode === "mic_and_meeting_audio" && levels && !input.micEnded && !input.shareEnded) {
    return (
      <span className="web-sound-status web-sound-status--dual">
        麦克风 <VolumeMeter name="麦克风音量" level={levels.microphone} phase={input.phase} />
        {" + 电脑声音 "}<VolumeMeter name="电脑声音音量" level={levels.display} phase={input.phase} />
      </span>
    );
  }
  const source = sourceLabel(input);
  return <>
    {source && <span className="web-sound-status">{source}</span>}
    {input.inputLevelAvailable !== false && !lostAllInputs(input)
      && <VolumeMeter name="输入音量" level={input.inputLevel} phase={input.phase} />}
  </>;
}

interface Props {
  input: BrowserMicrophoneState;
  elapsed: string;
  tone: string;
  weak: boolean;
  asr: RuntimeIndicator;
  onDetails: () => void;
}

export function RecordingBar({ input, elapsed, tone, weak, asr, onDetails }: Props) {
  const recording = input.phase === "recording";
  const paused = input.phase === "paused";
  const dot = recording ? "active" : paused ? "paused" : "busy";
  const label = paused ? "录音已暂停" : input.phase === "reconnecting" ? "连接恢复中"
    : input.phase === "stopping" ? "正在保存录音" : recording ? "正在录音" : "正在准备录音";
  const warning = input.recordingOnly ? "转写待补" : asr.state === "error" ? asr.label : null;
  return (
    <div className={`live-capture-telemetry${tone === "normal" ? "" : " live-capture-telemetry--" + tone}`}
      role="status" aria-live="polite" aria-label="实时收音与转写状态">
      <div className="live-telemetry__group">
        <span className="live-telemetry__item">
          <span className={`live-telemetry__dot live-telemetry__dot--${dot}`} aria-hidden="true" />
          <strong>{label}</strong>
        </span>
        <SourceMeters input={input} />
        <span className="live-telemetry__time">{elapsed}</span>
        {weak && <span>声音持续偏弱，请检查收音设备</span>}
        {warning && <span>{warning}</span>}
      </div>
      <div className="live-telemetry__actions">
        <button className="live-telemetry__link" type="button" onClick={onDetails}>详情</button>
      </div>
    </div>
  );
}
