import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { MeetingApi } from "../../api/client";
import { LocalCapabilities } from "./LocalCapabilities";

const engine = "sherpa_xasr_960";
const sources = [
  { id: "site_mirror", url: "https://mirror.example.com/model.tar.bz2" },
  { id: "official_github", url: "https://github.com/example/test/releases/download/v1/model.tar.bz2" },
];
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function mount(options: { legacy?: boolean; status?: string; upload?: Promise<Response>; mp3?: boolean; failed?: boolean; dir?: string } = {}) {
  let status = options.status ?? "not_installed";
  const api = {
    getLocalCapabilities: vi.fn(),
    getImportReadiness: vi.fn(async (ext: string) => ext === "wav" || options.mp3 !== false
      ? { state: "ready", message: "可用", provider: "sherpa_xasr_960_batch" }
      : { state: "unavailable", message: "请先安装 FFmpeg。" }),
  };
  const backend = vi.fn(async (path: string, init: RequestInit) => {
    if (path === "/providers/asr/engine") return reply({
      requested_engine: engine, status: options.failed ? "failed" : "idle_unloaded", legacy_funasr_visible: options.legacy,
    });
    if (path === "/v2/models/catalog") return reply({
      models_dir: options.dir ?? "D:/言迹 测试目录/models", selected_engine: engine, active_engine: null,
      models: [{ model_id: "xasr_960", status, sources, download_bytes: 134217728 }],
    });
    if (path === "/v2/models/import-archive") {
      const result = await options.upload ?? reply({ status: "ready" });
      if (result.ok) status = "ready";
      return result;
    }
    if (path === "/v2/models/download" && init.method === "POST") {
      return reply({ detail: { message: "官方源连接失败" } }, 503);
    }
    throw new Error(path);
  });
  vi.stubGlobal("fetch", backend);
  render(<LocalCapabilities api={api as unknown as MeetingApi} onOpenMeetings={vi.fn()} onOpenNotes={vi.fn()} />);
  return { api, backend };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete document.documentElement.dataset.talktraceEdition;
});

it.each([["source", false], ["thin", false], ["source", undefined]] as const)(
  "shows only lightweight services on %s with legacy flag %s", async (edition, legacy) => {
    document.documentElement.dataset.talktraceEdition = edition;
    const { api } = mount({ legacy, status: "ready" });
    expect(await screen.findByText(/支持 WAV、MP3、M4A/)).toBeVisible();
    expect(screen.getByText("X-ASR 960ms INT8")).toBeVisible();
    expect(screen.getByRole("heading", { name: "轻量中文语音模型" })).toBeVisible();
    expect(screen.getByText("已启用（开会自动加载）")).toBeVisible();
    expect(screen.queryByRole("button", { name: "一键启用" })).toBeNull();
    for (const name of ["实时转写", "导入录音转写"]) {
      const article = screen.getByRole("article", { name });
      expect(article).toHaveTextContent(name + " · X-ASR 960 ms");
      expect(within(article).getByRole("status")).toHaveTextContent("已就绪");
    }
    expect(screen.getByText(/准备会议时自动加载/)).toBeVisible();
    expect(document.body).not.toHaveTextContent(/FunASR|精修|GiB|完整能力包|兼容引擎/i);
    expect(screen.queryByLabelText("实时语音引擎")).toBeNull();
    expect(api.getLocalCapabilities).not.toHaveBeenCalled();
  },
);

it("reports limited file support when only WAV is available", async () => {
  mount({ status: "ready", mp3: false });
  expect(await screen.findByText("WAV 可用")).toBeVisible();
  expect(screen.getByText(/MP3.*M4A.*FFmpeg/)).toBeVisible();
});

it("uses the official source when selected and offers both manual links after failure", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  const { backend } = mount();
  const select = await screen.findByLabelText("模型下载源");
  expect(select).toHaveValue("auto");
  fireEvent.change(select, { target: { value: "official_github" } });
  fireEvent.click(screen.getByRole("button", { name: "一键下载（约 128 MB）" }));
  expect(await screen.findByText(/可切换官方源重试/)).toBeVisible();
  expect(backend).toHaveBeenCalledWith("/v2/models/download", expect.objectContaining({
    method: "POST", body: JSON.stringify({ model_id: "xasr_960", source: "official_github" }),
  }));
  fireEvent.click(screen.getByText("手动下载地址"));
  expect(screen.getAllByRole("link").map(link => link.getAttribute("href"))).toEqual(sources.map(s => s.url));
  for (const name of ["主站加速", "GitHub 官方"]) {
    fireEvent.click(screen.getByRole("button", { name: "复制" + name + "地址" }));
    expect(await screen.findByText("已复制" + name + "地址")).toBeVisible();
  }
  expect(writeText.mock.calls.flat()).toEqual(sources.map(s => s.url));
});

it("imports a model archive as multipart, prevents overlap and updates both rows without restart", async () => {
  let finish!: (result: Response) => void;
  const upload = new Promise<Response>(resolve => { finish = resolve; });
  const { backend } = mount({ upload });
  const input = await screen.findByLabelText("导入本地模型包");
  expect(input).toHaveAttribute("accept", ".tar.bz2,.tar.gz,.zip");
  const file = new File(["sample"], "语音模型.tar.bz2");
  fireEvent.change(input, { target: { files: [file] } });
  expect(await screen.findByText(/正在导入并校验/)).toBeVisible();
  expect(screen.getByRole("button", { name: "一键下载（约 128 MB）" })).toBeDisabled();
  const request = backend.mock.calls.find(([path]) => path === "/v2/models/import-archive")?.[1];
  expect(request?.method).toBe("POST");
  expect(request?.headers).not.toHaveProperty("Content-Type");
  expect(request?.headers).toHaveProperty("x-meeting-copilot-verification", "1");
  expect((request?.body as FormData).get("file")).toMatchObject({ name: file.name, size: file.size });
  finish(reply({ status: "ready" }));
  await waitFor(() => expect(screen.getAllByText("已就绪")).toHaveLength(2));
  expect(screen.queryByText(/正在导入并校验/)).toBeNull();
});

it("allows another attempt after a server-side archive rejection", async () => {
  const upload = Promise.resolve(reply({ detail: { message: "模型包校验失败，请重新下载。" } }, 422));
  mount({ upload });
  const input = await screen.findByLabelText("导入本地模型包");
  fireEvent.change(input, { target: { files: [new File(["x"], "broken.zip")] } });
  expect(await screen.findByText("模型包校验失败，请重新下载。")).toBeVisible();
  expect(screen.getByRole("button", { name: "导入本地模型包" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "一键下载（约 128 MB）" })).toBeEnabled();
  expect(screen.queryByText("已就绪")).toBeNull();
});


it("keeps recovery available after a selected model failed to load", async () => {
  mount({ status: "ready", failed: true });
  expect(await screen.findByText("语音引擎加载失败")).toBeVisible();
  expect(screen.queryByText("已启用（开会自动加载）")).toBeNull();
  expect(screen.getByRole("button", { name: "重试启用" })).toBeEnabled();
});
it("shortens long model paths while keeping the real path available to edit", async () => {
  const dir = "D:/工作资料/开会 记录/离线/语音模型";
  mount({ status: "ready", dir });
  expect(await screen.findByText("…/离线/语音模型")).toHaveAttribute("title", dir);
  fireEvent.click(screen.getByRole("button", { name: "修改目录" }));
  expect(screen.getByRole("textbox", { name: "模型存储位置" })).toHaveValue(dir);
});
