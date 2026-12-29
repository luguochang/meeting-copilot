import { AudioLines, LoaderCircle, Mic, MonitorSpeaker } from "lucide-react";
import type { MeetingInputSource } from "../../domain/events";
import type { SelectableAudioDevice } from "./preflightChecks";
import type { InputCheck, BrowserInputCheckStage, SystemAudioCheck } from "./preflightMicrophone";

import type { WebAudioMode } from "./webAudioMixer";
import { PREVIEW_AUDIBLE_LEVEL, type useWebSoundPreview } from "./useWebSoundPreview";
import "./webAudio.css";

interface SoundProps {
  canShare: boolean;
  sharing: boolean;
  webMode: WebAudioMode;
  splitAudio: boolean;
  preview: ReturnType<typeof useWebSoundPreview>;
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

function SoundMeter({ label, level }: { label: string; level: number }) {
  const audible = level >= PREVIEW_AUDIBLE_LEVEL;
  return <div className="preflight-input-meter" data-probe-status={audible ? "receiving_audio" : "silent"}>
    <span>{label}</span>
    <span className="preflight-input-meter-track"><span style={{ transform: `scaleX(${level})` }} /></span>
    <small>{audible ? "有声音" : level > 0 ? "声音低" : "安静"}</small>
  </div>;
}

function previewMessage(levels: NonNullable<SoundProps["preview"]["levels"]>, computerOnly: boolean) {
  if (!levels.heardDisplay) {
    return computerOnly || levels.heardMicrophone
      ? "暂未检测到电脑声音。请播放一段声音，看音量条是否有反应。"
      : "暂未检测到电脑声音。请播放音频，并对着麦克风说句话。";
  }
  if (computerOnly) return "已收到电脑声音。开始会议将沿用本次共享。";
  if (levels.heardMicrophone) return "已收到麦克风和电脑声音。开始会议将沿用本次共享。";
  if (levels.microphone >= PREVIEW_AUDIBLE_LEVEL) return "请继续说句话，检查麦克风音量。";
  return levels.microphone > 0
    ? "麦克风声音过低，请靠近说话或切换输入设备。"
    : "麦克风暂无声音，请说句话。如仍无声，请检查静音或切换输入设备。";
}

export function PreflightSound({
  busy, nativeDesktop, canShare, sharing, webMode, splitAudio, preview, selectWebMode, inputSource, inputCheck, systemAudioCheck, dualTrackAvailable, browserInputCheckStage,
  devices, systemAudioDevices, deviceId, systemAudioDeviceId, inputRms, inputLevel, inputLevelAvailable,
  selectMicrophone, selectMicrophoneDevice, selectSystemAudio, setSystemAudioDeviceId, selectDualTrack, checkInput,
}: SoundProps) {
  const computerOnly = webMode === "meeting_audio";
  const { levels, checking } = preview;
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
          <div className="launch-label">{computerOnly ? <MonitorSpeaker size={16} /> : <Mic size={16} />}<strong>{nativeDesktop ? "麦克风" : "收音"}</strong></div>
          {!nativeDesktop && <div role="group" aria-label="网页收音方式" className="web-sound-options">
            <button type="button" aria-pressed={!sharing} disabled={busy}
              onClick={() => selectWebMode("microphone")}>仅麦克风</button>
            <button type="button" aria-pressed={computerOnly} disabled={!canShare || busy}
              onClick={() => selectWebMode("meeting_audio")}>仅电脑声音</button>
            <button type="button" aria-pressed={webMode === "mic_and_meeting_audio"} disabled={!canShare || busy}
              onClick={() => selectWebMode("mic_and_meeting_audio")}>麦克风 + 电脑声音</button>
          </div>}
        </div>
        {!nativeDesktop && !canShare && <p className="web-sound-help">当前浏览器不支持共享电脑声音，可继续使用麦克风。</p>}
        {sharing && <p className="web-sound-help">
          桌面应用选「整个屏幕」并开启系统音频，会录入通知声。网页选对应标签页并共享音频。
          {!computerOnly && <><br />{splitAudio
            ? "两路分别转写和保存，建议戴耳机避免回声。"
            : "当前服务合并两路转写，同时说话可能漏字。建议戴耳机并轮流发言。"}</>}
        </p>}
        <div className="launch-device">
          {computerOnly ? <span className="web-sound-help">{levels ? `已共享 · ${levels.surface}` : "不会开启麦克风"}</span> :
          <label>
            <span className="sr-only">输入设备</span>
            <select
              value={deviceId}
              title={levels?.microphoneLabel || undefined}
              onChange={(event) => { preview.stop(); selectMicrophoneDevice(event.target.value); }}
              disabled={busy}
            >
              {!devices.length && <option value="">{levels?.microphoneLabel || "系统默认麦克风"}</option>}
              {devices.map((device, index) => (
                <option key={device.deviceId || `microphone-${index}`} value={device.deviceId}>
                  {(device.deviceId === deviceId && levels?.microphoneLabel) || device.label || `麦克风 ${index + 1}`}
                </option>
              ))}
            </select>
          </label>}
          {sharing ? <button type="button" className="secondary-button" disabled={busy}
            onClick={checking || levels ? preview.stop : () => void preview.check()}>
            {checking ? "取消检查" : levels ? "停止检查" : "共享并检查"}
          </button> :
          <button className="secondary-button" type="button" onClick={() => void checkInput()} disabled={busy || inputCheck === "checking"}>
            {inputCheck === "checking" ? <LoaderCircle className="spin" size={15} /> : null}
            {inputCheck === "receiving_audio" ? "重新检查" : "检查麦克风"}
          </button>}
        </div>
        {checking && <p className="web-sound-help" role="status">请在浏览器弹窗中选择声音来源并允许共享。</p>}
        {levels && <div className="web-preview">
          {!computerOnly && <SoundMeter label="麦克风" level={levels.microphone} />}
          <SoundMeter label="电脑声音" level={levels.display} />
          <p className="web-sound-help" role="status">{previewMessage(levels, computerOnly)}</p>
        </div>}
        {inputCheck === "checking" ? (
          <p className="preflight-help" role="status">
            {nativeDesktop
              ? "正在检查所选麦克风。安静时也可以录音。"
              : browserInputCheckStage === "permission"
                ? "等待麦克风权限：请在浏览器提示或地址栏左侧的麦克风图标中选择“允许”。没有弹窗时，请检查浏览器和系统的麦克风权限。8 秒内未返回会自动结束，可直接重试。"
                : "麦克风权限已通过，正在采样输入音量。安静时也可以录音。"}
          </p>
        ) : null}
        {!sharing && <div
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
        </div>}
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
