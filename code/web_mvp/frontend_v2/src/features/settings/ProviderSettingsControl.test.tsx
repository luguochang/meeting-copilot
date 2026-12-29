import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TauriInvoke } from "../../desktop/tauri";
import { ProviderSettingsControl } from "./ProviderSettingsControl";

const unconfigured = {
  command_status: "ok",
  configured: false,
  api_key_present: false,
  base_url: null,
  model: null,
  realtime_model: null,
  realtime_model_source: "not_configured",
  realtime_model_explicit: false,
  realtime_model_warning: null,
  correction_model: null,
  correction_model_source: "not_configured",
  correction_model_explicit: false,
  correction_model_warning: null,
  api_style: null,
  provider_label: "openai_compatible_gateway",
  runtime_synced: false,
  errors: [],
};

const configured = {
  ...unconfigured,
  configured: true,
  api_key_present: true,
  base_url: "https://relay.example",
  model: "gpt-test",
  realtime_model: "gpt-realtime-test",
  realtime_model_source: "runtime_realtime_model",
  realtime_model_explicit: true,
  realtime_model_warning: null,
  correction_model: "gpt-test",
  correction_model_source: "general_model_fallback",
  correction_model_explicit: false,
  correction_model_warning: "correction_model_inherits_general_model",
  api_style: "chat_completions",
  runtime_synced: true,
};

const realtimeProbe = {
  ok: true,
  operational: true,
  probe_kind: "pi_tool_call",
  tool_call_ready: true,
  realtime_ready: true,
  probe_latency_ms: 120,
  realtime_cutoff_ms: 2_500,
  usage: {
    prompt_tokens: 7,
    completion_tokens: 2,
    total_tokens: 9,
  },
};

const textProbe = { ok: true, operational: true, probe_kind: "text" };

const slowProbe = {
  ...realtimeProbe,
  realtime_ready: false,
  probe_latency_ms: 3_000,
};

const saved = { ...configured, runtime_synced: false };

const inheritedRealtimeModel = {
  ...configured,
  realtime_model: "gpt-test",
  realtime_model_source: "general_model_fallback",
  realtime_model_explicit: false,
  realtime_model_warning: "realtime_model_inherits_general_model",
};

const connectedProviderStatus = {
  text_probe_status: "succeeded",
  configured: true,
  runtime_synced: true,
  probe_status: "succeeded",
  model: "gpt-test",
  realtime_model: "gpt-realtime-test",
  operational: true,
  realtime_ready: true,
  probe_latency_ms: 120,
  probe_usage: realtimeProbe.usage,
  realtime_cutoff_ms: 2_500,
};

const emptyProviderStatus = {
  configured: false,
  runtime_synced: false,
  probe_status: "not_run",
  model: null,
  realtime_model: null,
};

const costStats = {
  currentSession: 0.12,
  today: 0.45,
  month: 1.2,
  breakdown: [{ tokens: 1234 }],
  currency: "CNY",
  costStatus: "estimated",
  estimated: true,
};

function jsonResponse(body: unknown) {
  return {
    ok: true,
    status: 200,
    json: vi.fn().mockResolvedValue(body),
  };
}

afterEach(() => {
  delete window.__TAURI__;
  delete window.__TAURI_INTERNALS__;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ProviderSettingsControl", () => {
  it("opens above the meeting header and returns focus after Escape or a backdrop click", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === "/providers/config") return jsonResponse(configured);
      if (String(input) === "/providers/status") return jsonResponse(connectedProviderStatus);
      return jsonResponse({});
    }));
    const user = userEvent.setup();
    render(<header className="app-header"><ProviderSettingsControl /></header>);
    const header = screen.getByRole("banner");
    const trigger = within(header).getByRole("button", { name: "打开 AI 设置" });
    await user.click(trigger);
    const dialog = await screen.findByRole("dialog", { name: "AI 设置" });
    const layer = dialog.parentElement!;
    expect(layer.parentElement).toBe(document.body);
    expect(header).toContainElement(trigger);
    const close = within(dialog).getByRole("button", { name: "关闭 AI 设置" });
    await waitFor(() => expect(close).toHaveFocus());
    await user.tab({ shift: true });
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    await user.tab();
    expect(close).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(layer).not.toBeInTheDocument();
    await waitFor(() => expect(trigger).toHaveFocus());

    await user.click(trigger);
    const reopened = await screen.findByRole("dialog", { name: "AI 设置" });
    const backdrop = reopened.parentElement!.querySelector<HTMLButtonElement>(".drawer-scrim")!;
    await user.click(backdrop);
    expect(reopened).not.toBeInTheDocument();
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  it.each([false, true])("checks the general text model independently when Pi is enabled=%s", async (enabled) => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/providers/config") return jsonResponse(configured);
      if (path === "/providers/status") return jsonResponse({ ...connectedProviderStatus, text_probe_status: "not_run" });
      if (path === "/settings/pi-coach") return jsonResponse({ enabled, available: true });
      if (path.startsWith("/providers/llm/probe")) {
        calls.push(path);
        if (path.endsWith("?scope=text")) return jsonResponse({ ok: true, operational: true, probe_kind: "text" });
        return { ...jsonResponse({ detail: { message: "模型不支持工具调用" } }), ok: false, status: 502 };
      }
      return jsonResponse(costStats);
    }));
    render(<ProviderSettingsControl />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "打开 AI 设置" }));
    const dialog = within(screen.getByRole("dialog"));
    await user.click(dialog.getByRole("button", { name: "测试连接" }));
    expect(await dialog.findByText("通用模型文字响应正常")).toBeVisible();
    expect(calls).toEqual(["/providers/llm/probe?scope=text"]);
    expect(dialog.queryByRole("button", { name: "测试 Pi 工具调用" })).toBeNull();
    expect(dialog.getByRole("switch", { name: "实时副驾" })).toHaveProperty("checked", enabled);
  });
  it("shows saved connection and feature switches before editing or diagnostics", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      switch (String(input)) {
        case "/providers/config": return jsonResponse(configured);
        case "/providers/status": return jsonResponse(connectedProviderStatus);
        case "/settings/pi-coach": return jsonResponse({ enabled: true, available: true });
        case "/settings/llm-correction": return jsonResponse({ enabled: true });
        default: return jsonResponse(costStats);
      }
    }));
    render(<ProviderSettingsControl />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog");
    expect(await within(dialog).findByText("gpt-test")).toBeVisible();
    expect(within(dialog).queryByRole("textbox", { name: "模型" })).not.toBeInTheDocument();
    const edit = within(dialog).getByRole("button", { name: "编辑连接" });
    expect(edit).toHaveAttribute("aria-expanded", "false");
    await user.click(edit);
    const modelInput = within(dialog).getByRole("textbox", { name: "模型" });
    expect(modelInput).toBeVisible();
    expect(edit).toHaveAttribute("aria-expanded", "true");
    expect(await within(dialog).findByRole("switch", { name: "大模型校对" })).toBeEnabled();
    expect(within(dialog).getByLabelText("今日用量")).toHaveTextContent("估算费用 ¥0.45");
    expect(within(dialog).queryByLabelText("AI 用量")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "移除配置" })).not.toBeInTheDocument();
    await user.click(within(dialog).getByText("诊断与用量"));
    expect(await within(dialog).findByLabelText("AI 用量")).toBeVisible();
    expect(within(dialog).getByLabelText("AI 用量")).toHaveTextContent("本月 1,234 token");
  });

  it("saves the Pi coach switch independently of provider credentials", async () => {
    const refreshMeeting = vi.fn();
    let enabled = true;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      switch (String(input)) {
        case "/providers/config": return jsonResponse(configured);
        case "/providers/status": return jsonResponse(connectedProviderStatus);
        case "/settings/pi-coach":
          if (init?.method === "PATCH") enabled = JSON.parse(String(init.body)).enabled;
          return jsonResponse({ enabled, available: true });
        default: return jsonResponse(costStats);
      }
    }));
    render(<ProviderSettingsControl onFeatureChanged={refreshMeeting} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "打开 AI 设置" }));
    const toggle = await screen.findByRole("switch", { name: "实时副驾" });
    expect(toggle).toBeChecked();
    await user.click(toggle);
    await waitFor(() => expect(toggle).not.toBeChecked());
    expect(refreshMeeting).toHaveBeenCalledTimes(1);
    expect(enabled).toBe(false);
  });

  it("shows an independent deep failure and leaves unprobed lanes unverified", async () => {
    const invoke = vi.fn(async () => configured);
    window.__TAURI__ = { core: { invoke: invoke as unknown as TauriInvoke } };
    const circuit = { state: "open", reason: "rate_limit", failure_count: 1, retry_after_ms: 1000, half_open: false, identity_generation: 1, last_failure_class: "rate_limit" };
    const lane = { configured: true, enabled: true, model: "gpt-realtime-test", model_source: "runtime_realtime_model", transport: "pi_tool_call", circuit_status: "not_applicable", circuit: null, admission_group: null, active_count: null, pending_count: null, max_active: null, probe_scope: "not_probed", probe_status: "not_run", last_result: null };
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      if (String(input) === "/providers/status") return Promise.resolve(jsonResponse({
        ...connectedProviderStatus,
        provider_lanes: {
          pi_realtime: { ...lane, circuit_status: "closed", probe_scope: "realtime_model_tool_call", probe_status: "succeeded" },
          pi_deep: { ...lane, circuit_status: "open", circuit },
          answer: { ...lane, circuit_status: "open", circuit },
          correction: { ...lane, model: "correct", transport: "json" },
        },
      }));
      if (String(input).startsWith("/cost/stats")) return Promise.resolve(jsonResponse(costStats));
      return Promise.reject(new Error("unexpected request"));
    }));
    render(<ProviderSettingsControl />);
    await waitFor(() => expect(screen.getByRole("button", { name: "打开 AI 设置" })).toHaveTextContent("AI 已连接"));
    await userEvent.setup().click(screen.getByRole("button", { name: "打开 AI 设置" }));
    await userEvent.setup().click(screen.getByText("诊断与用量"));
    const section = await screen.findByRole("region", { name: "AI 功能通道状态" });
    expect(within(section).getByText("暂不可用")).toBeVisible();
    expect(within(section).getByText("待测试")).toBeVisible();
    expect(within(section).getAllByText("状态未知")).toHaveLength(1);
    expect(within(section).queryByText("工具调用通过")).toBeNull();
  });

  it("keeps the connected model label after a component remount", async () => {
    const invoke = vi.fn(async (command: string) => {
      if (command === "provider_config_status") return configured;
      throw new Error(`unexpected command: ${command}`);
    });
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      if (String(input) === "/providers/status") return Promise.resolve(jsonResponse(connectedProviderStatus));
      return Promise.reject(new Error(`unexpected request: ${String(input)}`));
    }));
    window.__TAURI__ = { core: { invoke: invoke as unknown as TauriInvoke } };

    const first = render(<ProviderSettingsControl />);
    await waitFor(() => expect(screen.getByRole("button", { name: "打开 AI 设置" })).toHaveTextContent("AI 已连接 · gpt-test"));
    first.unmount();

    render(<ProviderSettingsControl />);
    await waitFor(() => expect(screen.getByRole("button", { name: "打开 AI 设置" })).toHaveTextContent("AI 已连接 · gpt-test"));
  });

  it("keeps a failed connection explicit after refresh", async () => {
    const invoke = vi.fn(async (command: string) => {
      if (command === "provider_config_status") return configured;
      throw new Error(`unexpected command: ${command}`);
    });
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      if (String(input) === "/providers/status") {
        return Promise.resolve(jsonResponse({
          ...connectedProviderStatus,
          probe_status: "failed",
          text_probe_status: "failed",
          operational: false,
          realtime_ready: false,
          probe_latency_ms: null,
          probe_usage: null,
        }));
      }
      return Promise.reject(new Error(`unexpected request: ${String(input)}`));
    }));
    window.__TAURI__ = { core: { invoke: invoke as unknown as TauriInvoke } };

    render(<ProviderSettingsControl />);
    expect(await screen.findByRole("button", { name: "打开 AI 设置" })).toHaveTextContent("AI 连接失败 · gpt-test");
  });

  it("keeps a verified general model available when the Pi circuit is open", async () => {
    const invoke = vi.fn(async (command: string) => {
      if (command === "provider_config_status") return configured;
      throw new Error(`unexpected command: ${command}`);
    });
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      if (String(input) === "/providers/status") {
        return Promise.resolve(jsonResponse({
          ...connectedProviderStatus,
          probe_status: "not_run",
          operational: null,
          realtime_ready: null,
          probe_latency_ms: null,
          probe_usage: null,
          realtime_circuit: {
            state: "open",
            reason: "realtime_provider_recovery_probe_required",
            failure_count: 3,
            retry_after_ms: 0,
            half_open: false,
            identity_generation: 4,
            last_failure_class: "timeout",
          },
        }));
      }
      return Promise.reject(new Error(`unexpected request: ${String(input)}`));
    }));
    window.__TAURI__ = { core: { invoke: invoke as unknown as TauriInvoke } };

    render(<ProviderSettingsControl />);
    const trigger = await screen.findByRole("button", { name: "打开 AI 设置" });
    expect(trigger).toHaveTextContent("AI 已连接 · gpt-test");
    await userEvent.click(trigger);
    const dialog = within(screen.getByRole("dialog"));
    await userEvent.click(dialog.getByText("诊断与用量"));
    expect(await dialog.findByText("即时回答")).toBeVisible();
    expect(dialog.queryByText(/连续实时请求失败/)).toBeNull();
  });

  it("keeps remote AI optional and limits the dialog to configuration work", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/providers/config") return Promise.resolve(jsonResponse(unconfigured));
      if (path === "/providers/status") return Promise.resolve(jsonResponse(emptyProviderStatus));
      if (path === "/settings/cost-stats") return Promise.resolve(jsonResponse({ breakdown: [] }));
      return Promise.reject(new Error(`unexpected request: ${path}`));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<ProviderSettingsControl />);

    await user.click(await screen.findByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog", { name: "AI 设置" });
    const baseUrlInput = within(dialog).getByLabelText("服务地址（Base URL）");
    expect(baseUrlInput).toHaveValue("https://api.deepseek.com");
    expect(within(dialog).getByLabelText("模型")).toHaveValue("deepseek-flash");
    expect(baseUrlInput).toHaveAttribute(
      "placeholder",
      "https://api.example.com/v1",
    );
    expect(within(dialog).getByText("未配置，不影响本地转写")).toBeVisible();
    await user.clear(baseUrlInput);
    expect(baseUrlInput).toHaveValue("");
    expect(within(dialog).getByText("配置有修改，尚未保存")).toBeVisible();
    expect(within(dialog).queryByRole("link")).not.toBeInTheDocument();
    expect(within(dialog).getAllByRole("button", { name: "测试连接" })).toHaveLength(1);
    expect(within(dialog).queryByText("AI 赞助商")).not.toBeInTheDocument();
    expect(within(dialog).queryByText("项目链接")).not.toBeInTheDocument();
    expect(dialog).not.toHaveTextContent("Provider 健康与使用边界");
    expect(dialog).not.toHaveTextContent("本地 ASR");
  });

  it("confirms unsaved changes before closing and restores focus after discard", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/providers/config") return Promise.resolve(jsonResponse(unconfigured));
      if (path === "/providers/status") return Promise.resolve(jsonResponse(emptyProviderStatus));
      if (path === "/settings/cost-stats") return Promise.resolve(jsonResponse({ breakdown: [] }));
      return Promise.reject(new Error(`unexpected request: ${path}`));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<ProviderSettingsControl />);

    const trigger = await screen.findByRole("button", { name: "打开 AI 设置" });
    await user.click(trigger);
    const dialog = screen.getByRole("dialog", { name: "AI 设置" });
    await user.type(within(dialog).getByLabelText("API Key"), "unsaved-key");
    await user.keyboard("{Escape}");

    expect(within(dialog).getByText("当前配置尚未保存，确定关闭吗？")).toBeVisible();
    expect(dialog).toBeVisible();
    await user.click(within(dialog).getByRole("button", { name: "继续编辑" }));
    expect(within(dialog).queryByText("当前配置尚未保存，确定关闭吗？")).not.toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "关闭 AI 设置" }));
    await user.click(within(dialog).getByRole("button", { name: "放弃修改" }));

    await waitFor(() => expect(screen.queryByRole("dialog", { name: "AI 设置" })).not.toBeInTheDocument());
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  it("requires a replacement key for a new service without sending an unsaved draft", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === "/providers/config") {
        return jsonResponse(init?.method === "PUT"
          ? { ...configured, base_url: "https://api.deepseek.com" }
          : configured);
      }
      if (String(input) === "/providers/status") return jsonResponse(connectedProviderStatus);
      return jsonResponse(costStats);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<ProviderSettingsControl />);
    await user.click(await screen.findByRole("button", { name: "打开 AI 设置" }));
    const dialog = within(screen.getByRole("dialog"));
    await user.click(await dialog.findByRole("button", { name: "编辑连接" }));
    const address = dialog.getByLabelText("服务地址（Base URL）");
    const key = dialog.getByLabelText("API Key");
    const save = dialog.getByRole("button", { name: "保存配置" });
    fireEvent.change(address, { target: { value: "https://RELAY.example:443/v1/" } });
    expect(key).not.toBeRequired();
    expect(save).toBeEnabled();
    await user.type(key, "test-key-for-old-draft");
    fireEvent.change(address, { target: { value: "https://api.deepseek.com" } });
    expect(key).toHaveValue("");
    expect(key).toBeRequired();
    expect(key).toHaveAttribute("placeholder", "输入新服务的 API Key");
    expect(save).toBeDisabled();
    expect(dialog.getByRole("button", { name: "测试连接" })).toBeDisabled();
    await user.click(save);
    const writes = () => fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT");
    expect(writes()).toHaveLength(0);
    await user.type(key, "test-deepseek-only");
    expect(save).toBeEnabled();
    await user.click(save);
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(JSON.parse(String(writes()[0][1]?.body))).toMatchObject({
      base_url: "https://api.deepseek.com", api_key: "test-deepseek-only",
    });
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/probe"))).toBe(false);
  });

  it("saves a Web configuration without probing, then tests it explicitly", async () => {
    const refreshMeeting = vi.fn();
    const user = userEvent.setup();
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/providers/config" && (!init || init.method === "GET")) return Promise.resolve(jsonResponse(unconfigured));
      if (path === "/providers/status") return Promise.resolve(jsonResponse(emptyProviderStatus));
      if (path === "/settings/cost-stats") return Promise.resolve(jsonResponse(costStats));
      if (path === "/providers/config" && init?.method === "PUT") return Promise.resolve(jsonResponse(configured));
      if (path === "/providers/llm/probe?scope=text") return Promise.resolve(jsonResponse(textProbe));
      return Promise.reject(new Error(`unexpected request: ${path}`));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<ProviderSettingsControl onFeatureChanged={refreshMeeting} />);

    await user.click(await screen.findByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog", { name: "AI 设置" });
    await user.clear(within(dialog).getByLabelText("服务地址（Base URL）"));
    await user.type(within(dialog).getByLabelText("服务地址（Base URL）"), "https://relay.example");
    await user.clear(within(dialog).getByLabelText("模型"));
    await user.type(within(dialog).getByLabelText("模型"), "gpt-test");
    await user.type(within(dialog).getByLabelText("API Key"), "fixture-provider-secret");
    await user.click(within(dialog).getByRole("button", { name: "保存配置" }));

    await waitFor(() => expect(within(dialog).getByText("AI 配置已保存，可测试通用模型的文字响应。")).toBeVisible());
    expect(refreshMeeting).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls.some(([input]) => String(input).startsWith("/providers/llm/probe"))).toBe(false);
    expect(within(dialog).getByRole("region", { name: "AI 连接状态" })).toHaveClass("provider-connection--untested");

    await user.click(within(dialog).getByRole("button", { name: "测试连接" }));

    const connectionRegion = within(dialog).getByRole("region", { name: "AI 连接状态" });
    await waitFor(() => expect(within(connectionRegion).getByText("通用模型文字响应正常")).toBeVisible());
    expect(screen.getByRole("dialog", { name: "AI 设置" })).toBeVisible();
    expect(within(dialog).getByRole("button", { name: "测试连接" })).toHaveClass("provider-test-button--connected");
    const saveCall = fetchMock.mock.calls.find(([input, init]) =>
      String(input) === "/providers/config" && init?.method === "PUT",
    );
    expect(saveCall?.[1]?.body).toBe(JSON.stringify({
      base_url: "https://relay.example",
      api_key: "fixture-provider-secret",
      model: "gpt-test",
      realtime_model: null,
      correction_model: null,
      api_style: "chat_completions",
    }));
  });

  it("keeps inherited realtime models blank and warns before a later save", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/providers/config" && (!init || init.method === "GET")) {
        return Promise.resolve(jsonResponse(inheritedRealtimeModel));
      }
      if (path === "/providers/status") {
        return Promise.resolve(jsonResponse(connectedProviderStatus));
      }
      if (path === "/settings/cost-stats") {
        return Promise.resolve(jsonResponse({ breakdown: [] }));
      }
      if (path === "/providers/config" && init?.method === "PUT") {
        return Promise.resolve(jsonResponse(inheritedRealtimeModel));
      }
      if (path === "/providers/llm/probe") {
        return Promise.resolve(jsonResponse({ ok: true }));
      }
      return Promise.reject(new Error(`unexpected request: ${path}`));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<ProviderSettingsControl />);

    await user.click(await screen.findByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog", { name: "AI 设置" });
    await user.click(await within(dialog).findByRole("button", { name: "编辑连接" }));
    await user.click(within(dialog).getByText("高级设置"));

    expect(within(dialog).getByLabelText("实时模型（可选）")).toHaveValue("");
    expect(within(dialog).getByText("实时副驾当前使用通用模型 gpt-test", { exact: false })).toBeVisible();
    expect(within(dialog).getByText("实时副驾当前使用通用模型 gpt-test", { exact: false })).toHaveTextContent(
      "实时副驾当前使用通用模型 gpt-test",
    );

    await user.clear(within(dialog).getByLabelText("模型"));
    await user.type(within(dialog).getByLabelText("模型"), "gpt-test-updated");
    await user.click(within(dialog).getByRole("button", { name: "保存配置" }));

    await waitFor(() => {
      const saveCall = fetchMock.mock.calls.find(([input, init]) =>
        String(input) === "/providers/config" && init?.method === "PUT",
      );
      expect(saveCall?.[1]?.body).toBe(JSON.stringify({
        base_url: "https://relay.example",
        api_key: null,
        model: "gpt-test-updated",
        realtime_model: null,
        correction_model: null,
        api_style: "chat_completions",
      }));
    });
  });

  it("stores a provider through Tauri without putting the saved key back into the form", async () => {
    const user = userEvent.setup();
    const invoke = vi.fn(async (command: string) => {
      if (command === "provider_config_status") return unconfigured;
      if (command === "provider_config_save") return configured;
      throw new Error(`unexpected command: ${command}`);
    });
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/providers/status") return Promise.resolve(jsonResponse(emptyProviderStatus));
      if (path === "/settings/cost-stats") return Promise.resolve(jsonResponse(costStats));
      if (path === "/providers/llm/probe") return Promise.resolve(jsonResponse({ ok: true }));
      return Promise.reject(new Error(`unexpected request: ${path}`));
    });
    vi.stubGlobal("fetch", fetchMock);
    window.__TAURI__ = { core: { invoke: invoke as unknown as TauriInvoke } };
    render(<ProviderSettingsControl />);

    await user.click(await screen.findByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog", { name: "AI 设置" });
    await user.clear(within(dialog).getByLabelText("服务地址（Base URL）"));
    await user.type(within(dialog).getByLabelText("服务地址（Base URL）"), "https://relay.example");
    await user.clear(within(dialog).getByLabelText("模型"));
    await user.type(within(dialog).getByLabelText("模型"), "gpt-test");
    await user.type(within(dialog).getByLabelText("API Key"), "fixture-desktop-secret");
    await user.click(within(dialog).getByRole("button", { name: "保存配置" }));

    await waitFor(() => expect(invoke).toHaveBeenCalledWith("provider_config_save", expect.objectContaining({
      apiKey: "fixture-desktop-secret",
    })));
    expect(within(dialog).getByLabelText("API Key")).toHaveValue("");
    expect(within(dialog).getByLabelText("API Key")).toHaveAttribute("placeholder", "留空以继续使用已保存密钥");
    const connectionRegion = within(dialog).getByRole("region", { name: "AI 连接状态" });
    await waitFor(() => expect(connectionRegion).toHaveClass("provider-connection--untested"));
    expect(connectionRegion).not.toHaveClass("provider-connection--connected");
    expect(within(connectionRegion).getByText("已保存，待测试")).toBeVisible();
  });

  it("syncs a saved desktop configuration only when the user tests it", async () => {
    const user = userEvent.setup();
    const invoke = vi.fn(async (command: string) => {
      if (command === "provider_config_status") return saved;
      if (command === "provider_config_sync") return configured;
      throw new Error(`unexpected command: ${command}`);
    });
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/providers/status") return Promise.resolve(jsonResponse({ ...connectedProviderStatus, runtime_synced: false, probe_status: "not_run" }));
      if (path === "/settings/cost-stats") return Promise.resolve(jsonResponse({ breakdown: [] }));
      if (path === "/providers/llm/probe?scope=text") return Promise.resolve(jsonResponse(textProbe));
      return Promise.reject(new Error(`unexpected request: ${path}`));
    });
    vi.stubGlobal("fetch", fetchMock);
    window.__TAURI__ = { core: { invoke: invoke as unknown as TauriInvoke } };
    render(<ProviderSettingsControl />);

    expect(await screen.findByRole("button", { name: "打开 AI 设置" })).toHaveTextContent("AI 待连接");
    expect(invoke).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog", { name: "AI 设置" });
    await user.click(within(dialog).getByRole("button", { name: "测试连接" }));

    await waitFor(() => expect(invoke).toHaveBeenCalledWith("provider_config_sync"));
    const connectionRegion = within(dialog).getByRole("region", { name: "AI 连接状态" });
    await waitFor(() => expect(within(connectionRegion).getByText("通用模型文字响应正常")).toBeVisible());
  });

  it("does not let legacy tool-call latency change support for text or copilot", async () => {
    const user = userEvent.setup();
    const invoke = vi.fn(async (command: string) => {
      if (command === "provider_config_status") return configured;
      throw new Error(`unexpected command: ${command}`);
    });
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/providers/status") return Promise.resolve(jsonResponse({
        ...connectedProviderStatus, realtime_ready: slowProbe.realtime_ready, probe_latency_ms: slowProbe.probe_latency_ms,
      }));
      if (path === "/settings/cost-stats") return Promise.resolve(jsonResponse({ breakdown: [] }));
      if (path === "/settings/pi-coach") return Promise.resolve(jsonResponse({ enabled: true, available: true }));
      return Promise.reject(new Error(`unexpected request: ${path}`));
    }));
    window.__TAURI__ = { core: { invoke: invoke as unknown as TauriInvoke } };
    render(<ProviderSettingsControl />);

    await user.click(await screen.findByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog", { name: "AI 设置" });
    const region = within(dialog).getByRole("region", { name: "AI 连接状态" });
    expect(await within(dialog).findByRole("switch", { name: "实时副驾" })).toBeChecked();
    expect(region).toHaveClass("provider-connection--connected");
    await user.click(within(dialog).getByText("诊断与用量"));
    expect(await within(dialog).findByText("即时回答")).toBeVisible();
    expect(dialog).not.toHaveTextContent(/工具调用|实时窗口/);
  });

  it("keeps readiness unknown when a legacy probe omits evidence", async () => {
    const user = userEvent.setup();
    const invoke = vi.fn(async (command: string) => {
      if (command === "provider_config_status") return configured;
      throw new Error(`unexpected command: ${command}`);
    });
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/providers/status") return Promise.resolve(jsonResponse(connectedProviderStatus));
      if (path === "/settings/cost-stats") return Promise.resolve(jsonResponse({ breakdown: [] }));
      if (path === "/providers/llm/probe?scope=text") return Promise.resolve(jsonResponse({ ok: true }));
      return Promise.reject(new Error(`unexpected request: ${path}`));
    }));
    window.__TAURI__ = { core: { invoke: invoke as unknown as TauriInvoke } };
    render(<ProviderSettingsControl />);

    await user.click(await screen.findByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog", { name: "AI 设置" });
    const region = within(dialog).getByRole("region", { name: "AI 连接状态" });
    await user.click(within(dialog).getByRole("button", { name: "测试连接" }));

    await waitFor(() => expect(region).toHaveClass("provider-connection--untested"));
    expect(region).not.toHaveClass("provider-connection--connected");
    expect(within(region).getByText("已保存，待测试")).toBeVisible();
    expect(await within(dialog).findByText("服务尚未返回文字连接测试结果。")).toBeVisible();
  });

  it("uses an in-app confirmation before removing a configuration", async () => {
    const refreshMeeting = vi.fn();
    const user = userEvent.setup();
    const cleared = { ...unconfigured };
    const invoke = vi.fn(async (command: string) => {
      if (command === "provider_config_status") return configured;
      if (command === "provider_config_clear") return cleared;
      throw new Error(`unexpected command: ${command}`);
    });
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/providers/status") return Promise.resolve(jsonResponse(connectedProviderStatus));
      if (path === "/settings/cost-stats") return Promise.resolve(jsonResponse({ breakdown: [] }));
      return Promise.reject(new Error(`unexpected request: ${path}`));
    }));
    window.__TAURI__ = { core: { invoke: invoke as unknown as TauriInvoke } };
    render(<ProviderSettingsControl onFeatureChanged={refreshMeeting} />);

    await user.click(await screen.findByRole("button", { name: "打开 AI 设置" }));
    const dialog = screen.getByRole("dialog", { name: "AI 设置" });
    await user.click(within(dialog).getByText("诊断与用量"));
    await user.click(within(dialog).getByRole("button", { name: "移除配置" }));
    expect(within(dialog).getByText("确定移除已保存的 AI 配置？")).toBeVisible();
    expect(invoke).not.toHaveBeenCalledWith("provider_config_clear");
    await user.click(within(dialog).getByRole("button", { name: "确认移除" }));

    await waitFor(() => expect(invoke).toHaveBeenCalledWith("provider_config_clear"));
    expect(refreshMeeting).toHaveBeenCalledTimes(1);
    expect(within(dialog).getByLabelText("服务地址（Base URL）")).toHaveValue("https://api.deepseek.com");
  });
});

it("delivery P0 shows an effective environment configuration after clearing web settings", async () => {
  const user = userEvent.setup();
  const effective = { ...configured, config_source: "environment", model: "local-env-model" };
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input) === "/providers/config") return jsonResponse(init?.method === "DELETE" ? effective : configured);
    if (String(input) === "/providers/status") return jsonResponse(connectedProviderStatus);
    return jsonResponse({});
  }));
  render(<ProviderSettingsControl />);
  await user.click(await screen.findByRole("button", { name: "打开 AI 设置" }));
  const dialog = screen.getByRole("dialog", { name: "AI 设置" });
  await user.click(within(dialog).getByText("诊断与用量"));
  await user.click(within(dialog).getByRole("button", { name: "移除配置" }));
  await user.click(within(dialog).getByRole("button", { name: "确认移除" }));
  expect(await within(dialog).findByText(/环境变量.*local-env-model/)).toBeVisible();
  expect(within(dialog).queryByRole("button", { name: "移除配置" })).toBeNull();
});
