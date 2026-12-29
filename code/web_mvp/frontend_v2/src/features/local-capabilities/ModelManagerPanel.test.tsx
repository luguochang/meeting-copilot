import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { LocalCapabilities } from "./LocalCapabilities";
import type { MeetingApi } from "../../api/client";

const base = "/v2/models";
const enginePath = "/providers/asr/engine";
const location = "D:/言迹 测试目录/models";
const model = {
  model_id: "xasr_960", display_name: "X-ASR 960ms INT8", version: "2026-06-05",
  installed_bytes: 104857600, download_bytes: 83886080, used_bytes: 0,
  status: "not_installed", stage: "not_installed", error: "未找到轻量语音模型。" as string | null, downloaded_bytes: 0,
  total_bytes: 83886080, percent: 0, speed_bps: 0,
};
const reply = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const busy = { ...model, status: "downloading", stage: "downloading", downloaded_bytes: 20971520, percent: 25, speed_bps: 2097152 };
const ready = { ...model, status: "ready", error: null, used_bytes: 104857600 };

function mount(initial = model, locked = false, engine = "funasr_pytorch") {
  const service = {
    dir: location, engine, model: initial, configError: false, active: false,
  };
  const backend = vi.fn(async (path: string, init: RequestInit) => {
    if (path === enginePath) return reply({
      legacy_funasr_visible: document.documentElement.dataset.talktraceEdition !== "thin",
      requested_engine: service.engine, status: service.active ? "ready" : "idle_unloaded",
      actual_engine: service.active ? service.engine : null,
    });
    if (path === base + "/catalog") return reply({
      models_dir: service.dir, config_path: "D:/中文目录/runtime_config.json", models_dir_locked: locked,
      active_engine: service.active ? service.engine : null, selected_engine: service.engine, models: [service.model],
    });
    if (path === base + "/download/xasr_960") return reply(service.model);
    if (path === base + "/config") {
      if (service.configError) return reply({ detail: { message: "正在录音，无法切换目录。" } }, 409);
      service.dir = JSON.parse(String(init.body)).models_dir;
      service.model = ready;
    }
    if (path === base + "/download") service.model = busy;
    if (path === base + "/download/xasr_960/cancel") service.model = { ...model, status: "cancelled" };
    if (path === base + "/activate") {
      service.engine = "sherpa_xasr_960";
      service.active = true;
    }
    return reply(service.model);
  });
  vi.stubGlobal("fetch", backend);
  const api = { getLocalCapabilities: async () => ({ deploymentMode: "source", errors: [] }) } as unknown as MeetingApi;
  const view = render(<LocalCapabilities api={api} onOpenMeetings={vi.fn()} onOpenNotes={vi.fn()} />);
  return { service, backend, view };
}

afterEach(() => {
  vi.unstubAllGlobals();
  delete document.documentElement.dataset.talktraceEdition;
});

it("shows just the portable model workflow and the current realtime engine in the thin bundle", async () => {
  document.documentElement.dataset.talktraceEdition = "thin";
  mount(model, false, "sherpa_xasr_960");
  expect(await screen.findByRole("button", { name: "一键下载（约 80 MB）" })).toBeEnabled();
  expect(await screen.findByText("请先完成上方轻量模型安装。")).toBeVisible();
  expect(screen.getByText("轻量便携版")).toBeVisible();
  expect(screen.getByText(/实时转写和导入录音共用轻量模型/)).toBeVisible();
  expect(screen.queryByLabelText("实时语音引擎")).not.toBeInTheDocument();
  expect(screen.queryByText(/FunASR|复制启动命令|导入完整能力包|兼容引擎/)).not.toBeInTheDocument();
  expect(screen.queryByText("录音转写")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "修改目录" })).toBeEnabled();
});

it("downloads, reports live progress and cancels without switching engines", async () => {
  const { backend } = mount();
  await screen.findByText("未下载");
  expect(screen.queryByText("未找到轻量语音模型。")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "一键下载（约 80 MB）" }));
  expect(await screen.findByRole("progressbar")).toHaveAttribute("aria-valuenow", "25");
  expect(screen.getByText(/20.0 MB.*80.0 MB/)).toBeVisible();
  expect(screen.getByText(/2.0 MB\/s/)).toBeVisible();
  expect(backend).toHaveBeenCalledWith(base + "/download", expect.objectContaining({
    method: "POST", body: JSON.stringify({ model_id: "xasr_960", source: "auto" }),
  }));
  fireEvent.click(screen.getByRole("button", { name: "取消下载" }));
  expect(await screen.findByText("已取消")).toBeVisible();
  expect(backend).toHaveBeenCalledWith(base + "/download/xasr_960/cancel", expect.objectContaining({ method: "POST" }));
  expect(screen.getByLabelText("实时语音引擎")).toHaveValue("funasr_pytorch");
});

it("rejoins an existing job and refreshes engine state after one-click activation", async () => {
  const { service, backend } = mount(busy);
  await screen.findByRole("progressbar");
  service.model = ready;
  expect(await screen.findByText(/已就绪.*占用 100.0 MB/, {}, { timeout: 2500 })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "一键启用" }));
  await screen.findByText("已启用（开会自动加载）");
  expect(backend).toHaveBeenCalledWith(base + "/activate", expect.objectContaining({ method: "POST" }));
  await waitFor(() => expect(screen.getByLabelText("实时语音引擎")).toHaveValue("sherpa_xasr_960"));
});

it("preserves edited paths on a rejected change and recognizes pre-installed files on save", async () => {
  const { service, backend } = mount();
  fireEvent.click(await screen.findByRole("button", { name: "修改目录" }));
  const draft = screen.getByRole("textbox", { name: "模型存储位置" });
  expect(draft).toHaveValue(location);
  expect(screen.getByRole("button", { name: "一键下载（约 80 MB）" })).toBeDisabled();
  const next = "E:/语音 模型/本机";
  fireEvent.change(draft, { target: { value: next } });
  service.configError = true;
  fireEvent.click(screen.getByRole("button", { name: "保存目录" }));
  await screen.findByText("正在录音，无法切换目录。");
  expect(draft).toHaveValue(next);
  service.configError = false;
  fireEvent.click(screen.getByRole("button", { name: "保存目录" }));
  expect(await screen.findByText(next)).toBeVisible();
  expect(screen.getByText(/已就绪.*占用/)).toBeVisible();
  expect(backend).toHaveBeenCalledWith(base + "/config", expect.objectContaining({
    method: "PUT", body: JSON.stringify({ models_dir: next }),
  }));
});

it("shows a failed verification and respects the administrator path override", async () => {
  mount({ ...model, status: "failed", error: "模型文件校验失败，请重新下载。" }, true);
  expect(await screen.findByText("模型文件校验失败，请重新下载。")).toBeVisible();
  expect(screen.queryByRole("button", { name: "修改目录" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "重新下载" }));
  await screen.findByRole("progressbar");
});

it.each([
  ["verifying", "正在校验"],
  ["extracting", "正在解压"],
])("shows the %s phase with cancellable controls", async (status, label) => {
  mount({ ...busy, status, stage: status });
  expect(await screen.findByText(label)).toBeVisible();
  expect(screen.getByRole("button", { name: "取消下载" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "修改目录" })).toBeDisabled();
});

it("does not confuse a selected idle model with a loaded engine", async () => {
  mount(ready, false, "sherpa_xasr_960");
  expect(await screen.findByText("已启用（开会自动加载）")).toBeVisible();
  expect(screen.queryByRole("button", { name: "一键启用" })).not.toBeInTheDocument();
  expect(screen.getByText(location)).toHaveAttribute("title", location);
  expect(screen.queryByText(/正在加载语音引擎/)).not.toBeInTheDocument();
});

it("allows the existing engine and package controls on older servers without a model catalog", async () => {
  vi.stubGlobal("fetch", vi.fn(async (path: string) => path === enginePath
    ? reply({ legacy_funasr_visible: true, requested_engine: "funasr_pytorch", status: "idle_unloaded" }) : reply({}, 404)));
  const api = { getLocalCapabilities: async () => ({ deploymentMode: "source", errors: [] }) } as unknown as MeetingApi;
  render(<LocalCapabilities api={api} onOpenMeetings={vi.fn()} onOpenNotes={vi.fn()} />);
  expect(await screen.findByLabelText("实时语音引擎")).toHaveValue("funasr_pytorch");
  expect(screen.getByRole("button", { name: "复制启动命令" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "一键下载（约 80 MB）" })).not.toBeInTheDocument();
});
