import { fireEvent, render, screen } from "@testing-library/react";
import { RealtimeEngineRow } from "./RealtimeEngineRow";
import { useAsrEngine } from "./useAsrEngine";
import { asrPreparationBlocker, parseAsrRuntimeStatus } from "../../api/schema";

const path = "/providers/asr/engine";
const snapshot = { legacy_funasr_visible: true, requested_engine: "sherpa_xasr_960", status: "ready", process_running: true };
const reply = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
function Control() {
  const state = useAsrEngine(true, "status");
  return <RealtimeEngineRow state={state} />;
}
afterEach(() => vi.unstubAllGlobals());

it("loads status without loading models, switches explicitly and releases an idle worker", async () => {
  const backend = vi.fn().mockResolvedValueOnce(reply(snapshot))
    .mockResolvedValueOnce(reply({ ...snapshot, requested_engine: "funasr_pytorch" }))
    .mockResolvedValueOnce(reply({ legacy_funasr_visible: true, requested_engine: "funasr_pytorch", status: "idle_unloaded", released: true }));
  vi.stubGlobal("fetch", backend);
  render(<Control />);
  const selector = await screen.findByLabelText("实时语音引擎");
  expect(selector).toHaveValue("sherpa_xasr_960");
  expect(backend).toHaveBeenCalledExactlyOnceWith(path, expect.objectContaining({ method: "GET" }));
  fireEvent.change(selector, { target: { value: "funasr_pytorch" } });
  await screen.findByText(/实时转写 · FunASR/);
  expect(backend).toHaveBeenCalledWith(path, expect.objectContaining({
    method: "PUT", body: JSON.stringify({ engine: "funasr_pytorch" }),
  }));
  fireEvent.click(screen.getByText("立即释放"));
  expect(await screen.findByText("已释放")).toBeVisible();
  expect(backend).toHaveBeenCalledWith(path + "/release", expect.objectContaining({ method: "POST" }));
  expect(screen.getByText("立即释放")).toBeDisabled();
});

it("shows the current engine and deferred choice separately during an active meeting", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(reply({
    ...snapshot, active_sessions: 1, pending_engine: "funasr_pytorch", actual_engine: "sherpa_xasr_960",
  })));
  render(<Control />);
  await screen.findByText(/本场使用 X-ASR 960 ms，下一场切换到 FunASR/);
  expect(screen.getByLabelText("实时语音引擎")).toHaveValue("funasr_pytorch");
  expect(screen.getByText("立即释放")).toBeDisabled();
});

it("keeps the prior choice on a failed switch", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(reply(snapshot))
    .mockResolvedValueOnce(reply({ detail: { message: "目标模型文件缺失" } }, 409)));
  render(<Control />);
  const selector = await screen.findByLabelText("实时语音引擎");
  fireEvent.change(selector, { target: { value: "funasr_pytorch" } });
  expect(await screen.findByRole("alert")).toHaveTextContent("目标模型文件缺失");
  expect(selector).toHaveValue("sherpa_xasr_960");
});

it("allows cold-start audio buffering only with the lazy runtime contract", () => {
  const runtime = { schema_version: "asr_runtime_status.v1", resident_enabled: true, resident: { process_ready: false } };
  expect(asrPreparationBlocker(parseAsrRuntimeStatus(runtime), null, "llm_only")).toContain("实时识别进程尚未就绪");
  expect(asrPreparationBlocker(parseAsrRuntimeStatus({ ...runtime, lazy_loading: true }), null, "llm_only")).toBeNull();
});
