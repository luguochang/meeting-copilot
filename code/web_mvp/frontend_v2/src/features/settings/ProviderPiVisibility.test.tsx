import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProviderSettingsControl } from "./ProviderSettingsControl";

const config = {
  command_status: "ok", configured: true, runtime_synced: true, api_key_present: true,
  base_url: "https://example.test", model: "example", realtime_model: "example",
  realtime_model_explicit: false, realtime_model_warning: "realtime_model_inherits_general_model",
  correction_model: "example", api_style: "chat_completions", errors: [],
};

function setup(experimentalPiVisible: boolean, waitForConfig?: Promise<void>, configured = true) {
  const calls: string[] = [];
  const lane = {
    configured: true, enabled: true, model: config.model, circuit_status: "closed",
    probe_scope: "not_probed", probe_status: "not_run",
  };
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    calls.push(path);
    switch (path) {
      case "/providers/config":
        await waitForConfig;
        return Response.json({ ...config, configured, api_key_present: configured, experimental_pi_visible: experimentalPiVisible });
      case "/providers/status":
        if (!configured) return Response.json({ configured: false });
        return Response.json({
          ...config, probe_status: "not_run",
          provider_lanes: {
            answer: { ...lane, probe_status: "succeeded" }, pi_realtime: lane, pi_deep: lane,
            direct_semantic: lane, correction: { ...lane, enabled: false },
          },
        });
      case "/settings/llm-correction":
      case "/settings/pi-coach":
        return Response.json({ enabled: true, available: true });
      case "/settings/cost-stats":
        return Response.json({ todayTokens: 123 });
      default:
        throw new Error("Unexpected request: " + path);
    }
  }));
  render(<ProviderSettingsControl />);
  return { user: userEvent.setup(), calls };
}

afterEach(() => { vi.unstubAllGlobals(); });

describe("Realtime copilot settings", () => {
  it("ignores the old hidden flag while loading and keeps the three core diagnostics", async () => {
    let finish!: () => void;
    const waiting = new Promise<void>((resolve) => { finish = resolve; });
    const { user, calls } = setup(false, waiting);
    await user.click(screen.getByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog");
    const ui = within(dialog);
    expect(await ui.findByRole("switch", { name: "实时副驾" })).toBeChecked();
    finish();
    const edit = await ui.findByRole("button", { name: "编辑连接" });
    expect(ui.queryByLabelText("本地与远程能力分工")).toBeNull();
    expect(await ui.findByLabelText("今日用量")).toHaveTextContent("123 token");
    await user.click(edit);
    await user.click(ui.getByText("高级设置"));
    await user.click(ui.getByText("诊断与用量"));
    expect(await ui.findByText("即时回答")).toBeVisible();
    expect(ui.getByText("结构化整理")).toBeVisible();
    expect(ui.getByText("文字校对")).toBeVisible();
    const statuses = within(ui.getByLabelText("AI 功能通道状态"));
    expect(statuses.getByText("已就绪")).toBeVisible();
    expect(statuses.getByText("待测试")).toBeVisible();
    expect(statuses.getByText("已关闭")).toBeVisible();
    expect(ui.getByLabelText("今日用量")).toHaveTextContent("123 token");
    expect(ui.getByRole("switch", { name: "大模型校对" })).toBeEnabled();
    expect(ui.getByRole("button", { name: "移除配置" })).toBeEnabled();
    expect(dialog).not.toHaveTextContent(/Pi|主动提醒|深入建议|实时教练|工具调用/);
    expect(calls).toContain("/settings/pi-coach");
  });

  it("labels the three core lanes on a fresh install without any AI credentials", async () => {
    const { user } = setup(false, undefined, false);
    await user.click(screen.getByRole("button", { name: "打开 AI 设置" }));
    await user.click(await screen.findByText("诊断与用量"));
    const lanes = within(await screen.findByLabelText("AI 功能通道状态"));
    expect(screen.getByLabelText("本地与远程能力分工")).toBeVisible();
    expect(lanes.getAllByText("未配置")).toHaveLength(3);
    expect(lanes.getByText("即时回答")).toBeVisible();
    expect(lanes.queryByText("主动提醒")).not.toBeInTheDocument();
  });

  it("does not resurrect tool probing or obsolete lanes when an older server enables Pi", async () => {
    const { user } = setup(true);
    await user.click(screen.getByRole("button", { name: "打开 AI 设置" }));
    const ui = within(screen.getByRole("dialog"));
    expect(ui.queryByRole("button", { name: "测试 Pi 工具调用" })).toBeNull();
    expect(await ui.findByRole("switch", { name: "实时副驾" })).toBeChecked();
    await user.click(ui.getByText("诊断与用量"));
    expect(await ui.findByText("即时回答")).toBeVisible();
    expect(screen.getByRole("dialog")).not.toHaveTextContent(/Pi|工具调用|主动提醒|深入建议/);
  });
});

it("notifies the transcript only after saving a correction toggle", async () => {
  const changed = vi.fn();
  window.addEventListener("talktrace:correction-changed", changed);
  try {
    const { user } = setup(false);
    await user.click(screen.getByRole("button", { name: "打开 AI 设置" }));
    await user.click(await screen.findByRole("switch", { name: "实时副驾" }));
    expect(changed).not.toHaveBeenCalled();
    await user.click(screen.getByRole("switch", { name: "大模型校对" }));
    expect(changed).toHaveBeenCalledTimes(1);
  } finally {
    window.removeEventListener("talktrace:correction-changed", changed);
  }
});
