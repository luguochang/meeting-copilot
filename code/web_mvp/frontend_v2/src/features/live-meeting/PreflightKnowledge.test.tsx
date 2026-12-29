import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { MeetingApi } from "../../api/client";
import type { MeetingEventTransport } from "../../api/eventTransport";
import { HttpKnowledgeApi } from "../../api/knowledge";
import { parseMeetingSnapshot } from "../../api/schema";
import { correctionCapabilityFixture, requestedCorrectionMode } from "../../test/correctionCapabilityFixture";
import { LiveMeetingWorkbench } from "./LiveMeetingWorkbench";
import type { BrowserMicrophoneController } from "./useBrowserMicrophone";

const meetingId = "pi-v2-04";
const context = {
  meeting_id: meetingId, project_id: "release", folder_id: null, selection_mode: "project",
  selected_document_ids: [], context_revision: 7,
};

class Probe {
  state = "running";
  async resume() {}
  async close() {}
  createAnalyser = () => ({ fftSize: 1024, getFloatTimeDomainData: (v: Float32Array) => v.fill(0.05) });
  createMediaStreamSource = () => ({ connect: vi.fn() });
}

afterEach(() => {
  window.localStorage.removeItem("talktrace.recording_notice_ack");
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

async function openPreflight(read: () => Promise<Response>, conflict = false) {
  const writes: unknown[] = [];
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url === `/v2/knowledge/meetings/${meetingId}/context`) {
      if (options?.method !== "PUT") return read();
      const selection = JSON.parse(String(options.body));
      writes.push(selection);
      if (conflict) return Response.json({}, { status: 409 });
      return Response.json({ context: { ...context, ...selection, context_revision: 8 } });
    }
    if (url.startsWith("/v2/knowledge/projects?")) return Response.json({
      items: [{ id: "release", name: "新版本发布", revision: 1, archived_at_ms: null }], has_more: false,
    });
    if (url.includes("/folders")) return Response.json({
      items: [{ id: "plans", project_id: "release", name: "发布计划", revision: 1 }], has_more: false,
    });
    if (url.startsWith("/providers/asr/correction-capability?")) {
      return Response.json(correctionCapabilityFixture(requestedCorrectionMode(url)));
    }
    if (url === "/v2/storage/preflight") return Response.json({ allowed: true });
    return Response.json({ asr: { realtime_asr_available: true }, llm: { configured: true } });
  });
  vi.stubGlobal("fetch", fetcher);
  vi.stubGlobal("AudioContext", Probe);
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: {
    enumerateDevices: async () => [{ kind: "audioinput", deviceId: "mic", label: "Test microphone" }],
    getUserMedia: async () => ({ getAudioTracks: () => [{ readyState: "live" }], getTracks: () => [] }),
  } });
  const api = {
    getSnapshot: async () => parseMeetingSnapshot({
      meeting_id: meetingId, last_seq: 1, segments: [], suggestions: [],
      runtime: { phase: "live", capture: { state: "inactive" } },
      copilot_v2: { enabled: true, latest: null, cards: [] },
    }),
    createMeeting: vi.fn(), getSpeakers: async () => [], saveMeetingPreparation: vi.fn(),
  } as unknown as MeetingApi;
  const knowledgeApi = new HttpKnowledgeApi();
  vi.spyOn(knowledgeApi, "listDocuments").mockResolvedValue({ items: [], hasMore: false, nextCursor: null });
  const transport: MeetingEventTransport = { kind: "sse", subscribe: () => () => {} };
  const capture = {
    state: { phase: "idle", inputLevel: 0 }, start: vi.fn(), acknowledgeCommitted: vi.fn(),
  } as unknown as BrowserMicrophoneController;
  render(<LiveMeetingWorkbench meetingId={meetingId} api={api} transport={transport}
    knowledgeApi={knowledgeApi} microphoneController={capture} />);
  fireEvent.click(await screen.findByRole("button", { name: "立即开始录音" }));
  const dialog = within(await screen.findByRole("dialog", { name: "准备开始会议" }));
  await dialog.findByText("本地中文实时识别可用");
  const start = async () => {
    vi.useFakeTimers();
    fireEvent.click(dialog.getByRole("button", { name: "检查麦克风" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(2600); });
    vi.useRealTimers();
    fireEvent.click(dialog.getByLabelText("我已告知参会者并确认可以录音"));
    fireEvent.click(dialog.getByRole("button", { name: "开始会议" }));
    if (!conflict) await waitFor(() => expect(capture.start).toHaveBeenCalledOnce());
  };
  return { writes, dialog, start, capture, fetcher };
}

it("shows the bound project when starting capture on an existing live meeting without rewriting it", async () => {
  const { dialog, start, writes } = await openPreflight(async () => Response.json({ context }));
  expect(await dialog.findByLabelText("会议资料项目")).toHaveValue("release");
  expect(await dialog.findByDisplayValue("新版本发布")).toBeVisible();
  await start();
  expect(writes).toEqual([]);
});

it.each([["d1", "d2"], []])("preserves the folder and explicit document scope without broadening a selection", async (...ids) => {
  const { dialog, start, writes, fetcher } = await openPreflight(async () => Response.json({
    context: { ...context, selection_mode: "documents", folder_id: "plans", selected_document_ids: ids },
  }));
  expect(await dialog.findByDisplayValue("发布计划")).toHaveValue("plans");
  expect(dialog.getByLabelText("会议资料选择方式")).toHaveValue(ids.length ? "selected" : "none");
  expect(fetcher.mock.calls.some(([url]) => url.endsWith("/briefing"))).toBe(false);
  await start();
  expect(writes).toEqual([]);
});

it.each(["pending", "failed", "wrong meeting"])("preserves the server scope when the context read is %s", async (kind) => {
  const { dialog, start, writes } = await openPreflight(async () => {
    if (kind === "pending") return new Promise<Response>(() => undefined);
    if (kind === "failed") return Response.json({}, { status: 503 });
    return Response.json({ context: { ...context, meeting_id: "other" } });
  });
  expect(dialog.queryByLabelText("会议资料项目")).toBeNull();
  await start();
  expect(writes).toEqual([]);
});

it("allows explicit removal and checks the saved revision before changing a binding", async () => {
  const { dialog, start, writes } = await openPreflight(async () => Response.json({ context }));
  fireEvent.change(await dialog.findByLabelText("会议资料项目"), { target: { value: "" } });
  await start();
  expect(writes).toEqual([{ project_id: null, folder_id: null, document_ids: null, expected_revision: 7 }]);
});

it("does not retry a conflicting edit blindly or start the microphone with a different scope", async () => {
  const { dialog, start, writes, capture } = await openPreflight(async () => Response.json({ context }), true);
  fireEvent.change(await dialog.findByLabelText("会议资料选择方式"), { target: { value: "none" } });
  await start();
  expect(await dialog.findByRole("button", { name: "重新读取资料范围" })).toBeVisible();
  expect(capture.start).not.toHaveBeenCalled();
  expect(writes).toEqual([{ project_id: "release", folder_id: null, document_ids: [], expected_revision: 7 }]);
});
