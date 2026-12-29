import { useCallback, useMemo, useRef, useState } from "react";
import type { MeetingInputSource } from "../../domain/events";
import type { readPreflight, SelectableAudioDevice } from "./preflightChecks";
import { resolveTauriInvoke } from "../../desktop/tauri";
import { isDualTrackCapabilityAvailable } from "../../desktop/dualTrackAdapter";
import {
  type NativeMicProbeResponse, type NativeSystemAudioPrepareResponse, type InputCheck,
  type BrowserInputCheckStage, type SystemAudioCheck, AUDIBLE_RMS_THRESHOLD, NATIVE_CAPTURE_REQUEST_TIMEOUT_MS,
  requestBrowserMicrophone, sampleBrowserInputLevel, operationWithTimeout, normalizeNativeProbeStatus, nativeProbeError, browserMicrophoneError,
} from "./preflightMicrophone";

import { sharedInputNames, supportsWebMeetingAudio, type WebAudioMode } from "./webAudioMixer";

type Devices = Awaited<ReturnType<typeof readPreflight>>;

export function usePreflightSound(busy: boolean, initialMode: WebAudioMode = "microphone") {
  const [devices, setDevices] = useState<SelectableAudioDevice[]>([]);
  const [deviceId, setDeviceId] = useState("");
  const [systemAudioDevices, setSystemAudioDevices] = useState<SelectableAudioDevice[]>([]);
  const [systemAudioDeviceId, setSystemAudioDeviceId] = useState("");
  const [inputSource, setInputSource] = useState<MeetingInputSource>("microphone");
  const [dualTrackAvailable, setDualTrackAvailable] = useState(false);
  const [systemAudioCheck, setSystemAudioCheck] = useState<SystemAudioCheck>("idle");
  const [inputCheck, setInputCheck] = useState<InputCheck>("idle");
  const [browserInputCheckStage, setBrowserInputCheckStage] = useState<BrowserInputCheckStage>("idle");
  const [inputLevel, setInputLevel] = useState(0);
  const [inputRms, setInputRms] = useState(0);
  const [inputLevelAvailable, setInputLevelAvailable] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const inputCheckRuntimeRef = useRef<{ generation: number; controller: AbortController | null }>({
    generation: 0,
    controller: null,
  });
  const nativeDesktop = Boolean(resolveTauriInvoke());
  const [selection, setWebMode] = useState<WebAudioMode | null>(null);
  const canShare = !nativeDesktop && supportsWebMeetingAudio();
  const webMode = canShare ? selection ?? initialMode : "microphone";
  const sharing = webMode !== "microphone";
  const computerOnly = webMode === "meeting_audio";
  const startAfterProbe = useRef(false);
  const cancelInputCheck = useCallback(() => {
    startAfterProbe.current = false;
    inputCheckRuntimeRef.current.generation += 1;
    inputCheckRuntimeRef.current.controller?.abort();
    inputCheckRuntimeRef.current.controller = null;
  }, []);
  const refreshDevices = useCallback((deviceResult: Devices["deviceResult"], dualTrackResult: Devices["dualTrackResult"]) => {
    const microphones = deviceResult.microphones;
    setDevices(microphones);
    setDeviceId((current) => microphones.some(device => device.deviceId === current) ? current : microphones.find((device) => device.isDefault)?.deviceId
      || microphones[0]?.deviceId || "");
    setSystemAudioDevices(deviceResult.systemAudio);
    setSystemAudioDeviceId((current) => current
      || deviceResult.systemAudio.find((device) => device.isDefault)?.deviceId
      || deviceResult.systemAudio[0]?.deviceId
      || "");
    setDualTrackAvailable(Boolean(dualTrackResult && isDualTrackCapabilityAvailable(dualTrackResult)));
  }, []);
  async function refreshBrowserMicrophones(track: MediaStreamTrack, signal: AbortSignal) {
    // Browsers may return unnamed devices until the first successful microphone grant.
    if (nativeDesktop || signal.aborted || !navigator.mediaDevices?.enumerateDevices) return;
    const available = await operationWithTimeout(
      () => navigator.mediaDevices.enumerateDevices(), 1_000, () => new Error("麦克风设备枚举超时"),
    ).catch(() => []);
    if (signal.aborted) return;
    const list = available.filter(item => item.kind === "audioinput" && item.deviceId)
      .map(({ deviceId, label }) => ({ deviceId, label, isDefault: deviceId === "default" }));
    if (!list.length) return;
    const grantedId = track.getSettings?.().deviceId || deviceId;
    const selected = list.find(item => item.deviceId === grantedId)
      ?? list.find(item => track.label && item.label === track.label)
      ?? list.find(item => item.isDefault);
    if (!selected) list.unshift({ deviceId: grantedId, label: track.label || "系统默认麦克风", isDefault: true });
    setDevices(list);
    setDeviceId(selected?.deviceId ?? grantedId);
  }
  const resetSource = useCallback(() => {
    setWebMode(null);
    setInputSource("microphone");
    setDualTrackAvailable(false);
    setSystemAudioCheck("idle");
    setInputCheck("idle");
    setBrowserInputCheckStage("idle");
    setInputLevel(0);
    setInputRms(0);
    setInputLevelAvailable(false);
  }, []);

  const selectedDevice = useMemo(
    () => devices.find((device) => device.deviceId === deviceId) ?? null,
    [deviceId, devices],
  );
  const selectedSystemAudioDevice = useMemo(
    () => systemAudioDevices.find((device) => device.deviceId === systemAudioDeviceId) ?? null,
    [systemAudioDeviceId, systemAudioDevices],
  );

  const selectMicrophone = () => {
    if (busy || systemAudioCheck === "checking") return;
    cancelInputCheck();
    setInputSource("microphone");
    setInputCheck("idle");
    setError(null);
    setMessage(null);
    setBrowserInputCheckStage("idle");
  };

  const selectMicrophoneDevice = (nextDeviceId: string) => {
    cancelInputCheck();
    setDeviceId(nextDeviceId);
    setInputCheck("idle");
    setBrowserInputCheckStage("idle");
    setInputLevel(0);
    setInputRms(0);
    setInputLevelAvailable(false);
    setError(null);
    setMessage(null);
  };

  const selectSystemAudio = async () => {
    if (busy || systemAudioCheck === "checking") return;
    const invoke = resolveTauriInvoke();
    if (!invoke) return;
    cancelInputCheck();
    setInputCheck("idle");
    setBrowserInputCheckStage("idle");
    setSystemAudioCheck("checking");
    setError(null);
    setMessage(null);
    try {
      const response = await operationWithTimeout(
        () => invoke<NativeSystemAudioPrepareResponse>("system_audio_adapter_prepare", undefined),
        NATIVE_CAPTURE_REQUEST_TIMEOUT_MS,
        () => new Error("系统音频采集检查超时，请确认桌面权限后重试"),
      );
      if (response.command_status !== "ok"
        || response.source !== "system_audio"
        || response.helper_present !== true
        || response.fallback_source !== null) {
        throw new Error(response.errors?.filter(Boolean).join("；") || "系统音频采集不可用");
      }
      setInputSource("system_audio");
      setSystemAudioCheck("available");
      setInputCheck("idle");
      setInputLevel(0);
      setInputRms(0);
      setInputLevelAvailable(false);
    } catch (selectionError) {
      setInputSource("microphone");
      setSystemAudioCheck("failed");
      const detail = selectionError instanceof Error ? selectionError.message : "完整桌面客户端未安装";
      setError(`系统音频采集不可用：${detail}`);
    }
  };

  const selectDualTrack = () => {
    if (busy || !dualTrackAvailable || systemAudioCheck === "checking") return;
    cancelInputCheck();
    setInputSource("dual_track");
    setError(null);
    setMessage(null);
    setInputCheck("idle");
    setBrowserInputCheckStage("idle");
    setInputLevel(0);
    setInputRms(0);
    setInputLevelAvailable(false);
  };

  const checkInput = async (startWhenReady = false) => {
    if (sharing || inputSource !== "microphone" || inputCheck === "checking") return;
    cancelInputCheck();
    startAfterProbe.current = startWhenReady;
    const generation = inputCheckRuntimeRef.current.generation;
    const controller = new AbortController();
    inputCheckRuntimeRef.current.controller = controller;
    const isCurrent = () => inputCheckRuntimeRef.current.generation === generation
      && inputCheckRuntimeRef.current.controller === controller
      && !controller.signal.aborted;
    setInputCheck("checking");
    setBrowserInputCheckStage(nativeDesktop ? "idle" : "permission");
    setError(null);
    setMessage(null);
    setInputLevel(0);
    setInputRms(0);
    setInputLevelAvailable(false);
    let failureStatus: InputCheck = "error";
    try {
      const invoke = resolveTauriInvoke();
      if (invoke) {
        const response = await operationWithTimeout(
          () => invoke<NativeMicProbeResponse>(
            "mic_adapter_probe",
            deviceId ? { deviceId } : undefined,
          ),
          NATIVE_CAPTURE_REQUEST_TIMEOUT_MS,
          () => new Error("麦克风设备检查超时，请确认桌面权限后重试"),
        );
        if (!isCurrent()) return;
        const probeStatus = normalizeNativeProbeStatus(response);
        if (probeStatus === "permission_denied" || probeStatus === "no_device") {
          failureStatus = probeStatus;
          throw new Error(nativeProbeError(response));
        }
        if (response.command_status !== "ok"
          || response.sampled !== true
          || typeof response.rms !== "number"
          || typeof response.level !== "number"
          || typeof response.duration_ms !== "number"
          || !Number.isFinite(response.rms)
          || !Number.isFinite(response.level)
          || response.duration_ms < 2_000
          || response.duration_ms > 3_000) {
          throw new Error(nativeProbeError(response));
        }
        setInputRms(Math.max(0, Math.min(1, response.rms)));
        setInputLevel(Math.max(0, Math.min(1, response.level)));
        setInputLevelAvailable(true);
        if (probeStatus === "silent") {
          setInputCheck("silent");
          setBrowserInputCheckStage("idle");
          setMessage("麦克风已连接。当前安静，可以开始录音；如正在讲话，请核对输入设备。");
          return;
        }
        if (probeStatus !== "receiving_audio") throw new Error(nativeProbeError(response));
      } else {
        if (!navigator.mediaDevices?.getUserMedia) throw new Error("当前环境不支持麦克风访问");
        let stream: MediaStream | null = null;
        try {
          stream = await requestBrowserMicrophone({
            audio: deviceId ? { deviceId: { exact: deviceId } } : true,
            video: false,
          }, controller.signal);
          if (!isCurrent()) return;
          // Keep permission waiting separate from the analyser window. This
          // is the point where the browser has returned a MediaStream and the
          // user can see that authorization succeeded.
          setBrowserInputCheckStage("sampling");
          const activeTrack = stream.getAudioTracks().find((track) => track.readyState === "live");
          if (!activeTrack) throw new DOMException("没有可用的麦克风设备", "NotFoundError");
          const probe = await sampleBrowserInputLevel(stream, (rms, level) => {
            if (!isCurrent()) return;
            setInputRms(rms);
            setInputLevel(level);
            setInputLevelAvailable(true);
          }, controller.signal);
          if (!isCurrent()) return;
          setInputRms(probe.rms);
          setInputLevel(probe.level);
          setInputLevelAvailable(true);
          if (probe.peakRms < AUDIBLE_RMS_THRESHOLD) {
            setInputCheck("silent");
            setBrowserInputCheckStage("idle");
            setMessage("麦克风已连接。当前安静，可以开始录音；如正在讲话，请核对输入设备。");
            return;
          }
        } finally {
          stream?.getTracks().forEach((track) => track.stop());
        }
      }
      if (!isCurrent()) return;
      setInputCheck("receiving_audio");
      setBrowserInputCheckStage("idle");
      setMessage("正常收到声音，麦克风可用");
    } catch (inputError) {
      if (!isCurrent()) return;
      if (resolveTauriInvoke()) {
        setInputCheck(failureStatus);
        setBrowserInputCheckStage("idle");
        setError(inputError instanceof Error ? inputError.message : "麦克风检查失败");
      } else {
        const failure = browserMicrophoneError(inputError);
        setInputCheck(failure.status);
        setBrowserInputCheckStage("idle");
        setError(failure.message);
      }
    } finally {
      if (inputCheckRuntimeRef.current.controller === controller) {
        inputCheckRuntimeRef.current.controller = null;
      }
    }
  };

  const device = {
    inputSource,
    inputDeviceId: computerOnly ? null : inputSource === "microphone"
      ? deviceId || null
      : inputSource === "system_audio" ? systemAudioDeviceId || null : null,
    inputDeviceName: webMode !== "microphone" ? sharedInputNames[webMode] : inputSource === "dual_track"
      ? "麦克风 + 系统音频"
      : inputSource === "system_audio" ? selectedSystemAudioDevice?.label || "系统音频"
      : selectedDevice?.label || (nativeDesktop ? "系统默认麦克风" : null),
  };
  const selectWebMode = (mode: WebAudioMode) => {
    if (busy || mode === webMode || (mode !== "microphone" && !canShare)) return;
    cancelInputCheck();
    setWebMode(mode);
    setInputCheck("idle");
    setBrowserInputCheckStage("idle");
    setInputLevel(0);
    setInputLevelAvailable(false);
    setError(null);
    setMessage(null);
  };
  const microphoneReady = sharing || inputSource !== "microphone" || inputCheck === "receiving_audio" || inputCheck === "silent";
  const checkOnStart = !sharing && !nativeDesktop && inputSource === "microphone" && inputCheck === "idle";
  const sourceReady = microphoneReady
    && (inputSource !== "system_audio" || systemAudioCheck === "available")
    && (inputSource !== "dual_track" || dualTrackAvailable);
  return {
    device, refreshDevices, refreshBrowserMicrophones, resetSource, error, message, setError, setMessage, cancelInputCheck,
    startAfterProbe, sourceReady, microphoneReady, checkOnStart, sharing,
    finishProbe: () => { cancelInputCheck(); setInputCheck("idle"); setBrowserInputCheckStage("idle"); },
    sound: {
      busy, nativeDesktop, canShare, sharing, webMode, selectWebMode, inputSource, inputCheck, systemAudioCheck, dualTrackAvailable, browserInputCheckStage,
      devices, systemAudioDevices, deviceId, systemAudioDeviceId, inputRms, inputLevel, inputLevelAvailable,
      selectMicrophone, selectMicrophoneDevice, selectSystemAudio, setSystemAudioDeviceId, selectDualTrack, checkInput,
    },
  };
}
