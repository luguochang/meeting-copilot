import type { AudioTrackId } from "../../api/schema";

export function audioTrackLabel(trackId: AudioTrackId): string {
  return trackId === "microphone" ? "我的麦克风" : "会议声音";
}

export function audioTrackStatusLabel(status: string): string {
  if (status === "ready") return "已保存";
  if (status === "active") return "正在录制";
  if (status === "sealed" || status === "exporting") return "正在整理";
  if (status === "interrupted") return "录制中断";
  if (status === "failed") return "录制失败";
  if (status === "missing") return "没有录到";
  return "暂不可用";
}

export function audioErrorMessage(errorClass: string | null): string {
  if (errorClass === "screen_capture_permission_denied") return "未获得会议声音权限";
  if (errorClass === "microphone_permission_denied") return "未获得麦克风权限";
  if (errorClass === "content_unavailable") return "没有可录制的会议声音";
  if (errorClass === "device_disconnected") return "录音设备已断开";
  if (errorClass === "capture_interrupted") return "录音过程中断";
  return "录音没有完成，系统未提供更具体原因";
}

export function formatAudioDuration(durationMs: number): string {
  const totalSeconds = Math.max(0, Math.round(durationMs / 1_000));
  const hours = Math.floor(totalSeconds / 3_600);
  const minutes = Math.floor((totalSeconds % 3_600) / 60);
  const seconds = totalSeconds % 60;
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`
    : `${minutes}:${String(seconds).padStart(2, "0")}`;
}
