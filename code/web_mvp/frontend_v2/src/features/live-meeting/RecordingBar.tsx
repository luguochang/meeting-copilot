import type { BrowserMicrophoneState } from "./useBrowserMicrophone";
import type { RuntimeIndicator } from "../../domain/events";
import "./recordingBar.css";

function sourceLabel(state: BrowserMicrophoneState) {
  if (!state.webAudioMode) return null;
  if (state.micEnded) return state.webAudioMode === "microphone"
    ? "收音已中断" : "麦克风已断开，当前仅录制会议声音";
  if (state.shareEnded) return "会议声音共享已停止，当前继续录制麦克风";
  return state.webAudioMode === "mic_and_meeting_audio" ? "麦克风 + 会议声音" : "仅麦克风";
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
  const meter = recording ? Math.min(1, Math.max(0.05, input.inputLevel * 4.5)) : 0;
  const source = sourceLabel(input);
  const warning = input.recordingOnly ? "转写待补" : asr.state === "error" ? asr.label : null;
  return (
    <div className={`live-capture-telemetry${tone === "normal" ? "" : " live-capture-telemetry--" + tone}`}
      role="status" aria-live="polite" aria-label="实时收音与转写状态">
      <div className="live-telemetry__group">
        <span className="live-telemetry__item">
          <span className={`live-telemetry__dot live-telemetry__dot--${dot}`} aria-hidden="true" />
          <strong>{label}</strong>
        </span>
        {source && <span className="web-sound-status">{source}</span>}
        {input.inputLevelAvailable !== false && <span className="live-telemetry__item live-telemetry__meter"
          role="meter" aria-label="输入音量" aria-valuemin={0} aria-valuemax={100}
          aria-valuenow={Math.round(meter * 100)}
          aria-valuetext={paused ? "已暂停" : input.inputLevel >= 0.035 ? "检测到声音" : "当前较安静"}>
          <span className="live-telemetry__meter-track" aria-hidden="true">
            <span className="live-telemetry__meter-fill" style={{ transform: `scaleX(${meter})` }} />
          </span>
        </span>}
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
