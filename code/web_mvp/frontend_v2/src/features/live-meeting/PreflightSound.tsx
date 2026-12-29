import { AudioLines, LoaderCircle, Mic, MonitorSpeaker } from "lucide-react";
import type { MeetingInputSource } from "../../domain/events";
import type { SelectableAudioDevice } from "./preflightChecks";
import type { InputCheck, BrowserInputCheckStage, SystemAudioCheck } from "./preflightMicrophone";

import type { WebAudioMode } from "./webAudioMixer";
import "./webAudio.css";

interface SoundProps {
  canShare: boolean;
  sharing: boolean;
  selectWebMode(mode: WebAudioMode): void;
  busy: boolean;
  nativeDesktop: boolean;
  inputSource: MeetingInputSource;
  inputCheck: InputCheck;
  systemAudioCheck: SystemAudioCheck;
  dualTrackAvailable: boolean;
  browserInputCheckStage: BrowserInputCheckStage;
  devices: SelectableAudioDevice[];
  systemAudioDevices: SelectableAudioDevice[];
  deviceId: string;
  systemAudioDeviceId: string;
  inputRms: number;
  inputLevel: number;
  inputLevelAvailable: boolean;
  selectMicrophone(): void;
  selectMicrophoneDevice(id: string): void;
  selectSystemAudio(): Promise<void>;
  setSystemAudioDeviceId(id: string): void;
  selectDualTrack(): void;
  checkInput(): Promise<void>;
}

export function PreflightSound({
  busy, nativeDesktop, canShare, sharing, selectWebMode, inputSource, inputCheck, systemAudioCheck, dualTrackAvailable, browserInputCheckStage,
  devices, systemAudioDevices, deviceId, systemAudioDeviceId, inputRms, inputLevel, inputLevelAvailable,
  selectMicrophone, selectMicrophoneDevice, selectSystemAudio, setSystemAudioDeviceId, selectDualTrack, checkInput,
}: SoundProps) {
  return <>
    {nativeDesktop ? (
      <div id="preflight-audio-source" tabIndex={-1} className="preflight-source-field">
        <span className="preflight-source-label">会议声音来源</span>
        <div
          className={`preflight-source-segmented${dualTrackAvailable ? " has-dual-track" : ""}`}
          role="radiogroup"
          aria-label="会议声音来源"
        >
          <button
            className={inputSource === "microphone" ? "is-selected" : ""}
            type="button"
            role="radio"
            aria-checked={inputSource === "microphone"}
            onClick={selectMicrophone}
            disabled={busy || systemAudioCheck === "checking"}
          >
            <Mic size={16} />
            麦克风
          </button>
          <button
            className={inputSource === "system_audio" ? "is-selected" : ""}
            type="button"
            role="radio"
            aria-checked={inputSource === "system_audio"}
            onClick={() => void selectSystemAudio()}
            disabled={busy || systemAudioCheck === "checking"}
          >
            {systemAudioCheck === "checking"
              ? <LoaderCircle className="spin" size={16} />
              : <MonitorSpeaker size={16} />}
            系统音频
          </button>
          {dualTrackAvailable ? (
            <button
              className={inputSource === "dual_track" ? "is-selected" : ""}
              type="button"
              role="radio"
              aria-checked={inputSource === "dual_track"}
              onClick={selectDualTrack}
              disabled={busy || systemAudioCheck === "checking"}
            >
              <AudioLines size={16} />
              双轨
            </button>
          ) : null}
        </div>
      </div>
    ) : null}

    {inputSource === "microphone" ? (
      <div id="preflight-microphone" tabIndex={-1} className="preflight-field-group">
        <div className="web-sound-header">
          <div className="launch-label"><Mic size={16} /><strong>{nativeDesktop ? "麦克风" : "收音"}</strong></div>
          {!nativeDesktop && <div role="group" aria-label="网页收音方式" className="web-sound-options">
            <button type="button" aria-pressed={!sharing} disabled={busy || inputCheck === "checking"}
              onClick={() => selectWebMode("microphone")}>仅麦克风</button>
            <button type="button" aria-pressed={sharing} disabled={!canShare || busy || inputCheck === "checking"}
              onClick={() => selectWebMode("mic_and_meeting_audio")}>麦克风 + 会议声音</button>
          </div>}
        </div>
        {!nativeDesktop && !canShare && <p className="web-sound-help">当前浏览器不支持共享会议声音，可继续使用麦克风。</p>}
        {sharing && <p className="web-sound-help">点开始后请选择会议标签页或整个屏幕，并勾选左下角『共享音频』，副驾就能同时听清对面提问。</p>}
        <div className="launch-device">
          <label>
            <span className="sr-only">输入设备</span>
            <select
              value={deviceId}
              onChange={(event) => selectMicrophoneDevice(event.target.value)}
              disabled={busy}
            >
              {!devices.length && <option value="">系统默认麦克风</option>}
              {devices.map((device, index) => (
                <option key={device.deviceId || `microphone-${index}`} value={device.deviceId}>
                  {device.label || `麦克风 ${index + 1}`}
                </option>
              ))}
            </select>
          </label>
          <button className="secondary-button" type="button" onClick={() => void checkInput()} disabled={busy || inputCheck === "checking"}>
            {inputCheck === "checking" ? <LoaderCircle className="spin" size={15} /> : null}
            {inputCheck === "receiving_audio" ? "重新检查" : "检查麦克风"}
          </button>
        </div>
        {inputCheck === "checking" ? (
          <p className="preflight-help" role="status">
            {nativeDesktop
              ? "正在检查所选麦克风。安静时也可以录音。"
              : browserInputCheckStage === "permission"
                ? "等待麦克风权限：请在浏览器提示或地址栏左侧的麦克风图标中选择“允许”。没有弹窗时，请检查浏览器和系统的麦克风权限。8 秒内未返回会自动结束，可直接重试。"
                : "麦克风权限已通过，正在采样输入音量。安静时也可以录音。"}
          </p>
        ) : null}
        <div
          className="preflight-input-meter"
          data-probe-status={inputCheck}
          aria-label={inputLevelAvailable ? `输入音量 ${(inputRms * 100).toFixed(1)}%` : "检查后显示输入音量"}
        >
          <span>输入音量</span>
          <span className="preflight-input-meter-track"><span style={{ transform: `scaleX(${inputLevel})` }} /></span>
          <small>{inputLevelAvailable
            ? `${(inputRms * 100).toFixed(1)}%`
            : inputCheck !== "checking"
              ? "尚未检查"
              : browserInputCheckStage === "permission"
                ? "等待授权"
                : "采样中"}</small>
        </div>
      </div>
    ) : (
      <div className="preflight-system-audio-summary">
        {inputSource === "dual_track" ? <AudioLines size={18} /> : <MonitorSpeaker size={18} />}
        <div>
          <strong>{inputSource === "dual_track" ? "双轨" : "系统音频"}</strong>
          <p>
            {inputSource === "dual_track"
              ? "同时采集麦克风和系统音频；任一轨失败都会中止本次采集。"
              : "将采集本机播放的会议声音，不会同时启动麦克风。"}
          </p>
          {inputSource === "system_audio" && systemAudioDevices.length ? (
            <label>
              <span className="sr-only">系统音频设备</span>
              <select
                value={systemAudioDeviceId}
                onChange={(event) => setSystemAudioDeviceId(event.target.value)}
                disabled={busy}
              >
                {systemAudioDevices.map((device, index) => (
                  <option key={device.deviceId || `system-audio-${index}`} value={device.deviceId}>
                    {device.label || `系统音频 ${index + 1}`}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          <small>
            {systemAudioDevices.length
              ? "Windows 将从所选播放设备的 WASAPI loopback 采集声音。"
              : "开始会议时 macOS 会请求“屏幕与系统音频录制”权限。"}
          </small>
        </div>
      </div>
    )}
  </>;
}
