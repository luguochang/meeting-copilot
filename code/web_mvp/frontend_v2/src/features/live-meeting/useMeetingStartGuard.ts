import { useLayoutEffect, useRef } from "react";
import type { MeetingApi } from "../../api/client";
import { discoverMeetingNavigation } from "../../app/meetingNavigationState";
import type { ActiveMeetingNavigation } from "../../components/ProductNavigation";
import type { MicrophonePhase } from "./useBrowserMicrophone";

const externalCapture = "另一窗口正在录音，请先在那里结束录音。若已关窗，请稍等约 30 秒。";

function captureBlocker(active: ActiveMeetingNavigation | null | undefined, phase: MicrophonePhase) {
  if (active?.state === "external") return externalCapture;
  if (active?.state === "paused" || phase === "paused") return "录音已暂停。请先返回并结束这场会议，再开始新会议。";
  if (active?.state === "reconnecting" || phase === "reconnecting") return "正在恢复录音连接，请先返回原会议确认录音状态。";
  if (phase === "stopping") return "正在保存上一场录音，完成后即可开始新会议。";
  if (active?.state === "capturing" || !["idle", "ended", "error"].includes(phase)) {
    return "当前会议正在使用录音设备。请先返回并结束录音，再开始新会议。";
  }
  return "";
}

export function useMeetingStartGuard(active: ActiveMeetingNavigation | null | undefined, phase: MicrophonePhase) {
  const blocker = captureBlocker(active, phase);
  const latest = useRef(blocker);
  useLayoutEffect(() => { latest.current = blocker; }, [blocker]);

  // A live history entry alone does not own the microphone. Check again across
  // async preparation steps, including the gap between navigation polls.
  function assertAvailable() {
    if (latest.current) throw new Error(latest.current);
  }

  async function checkBeforeCreate(api: MeetingApi) {
    assertAvailable();
    const recorded = new Set<string>();
    if (active?.state === "recoverable") recorded.add(active.meetingId);
    if (!api.listMeetingsPage) return recorded;
    const page = await api.listMeetingsPage({ status: "live", limit: 100 });
    if (discoverMeetingNavigation(page.meetings, null).externalMeetingId) throw new Error(externalCapture);
    assertAvailable();
    for (const item of page.meetings) {
      if (item.capture?.trackCount || item.segmentCount || item.audioDurationMs) recorded.add(item.meetingId);
    }
    return recorded;
  }

  return { blocker, checkBeforeCreate, assertAvailable };
}
