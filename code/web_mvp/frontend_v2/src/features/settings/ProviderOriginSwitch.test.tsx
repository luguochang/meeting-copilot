import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProviderSettingsControl } from "./ProviderSettingsControl";

const relay = {
  command_status: "ok", configured: true, runtime_synced: true, api_key_present: true,
  base_url: "https://relay.example/v1", model: "gpt-6-sol", api_style: "responses",
  realtime_model: "gpt-6-sol", correction_model: "gpt-6-sol",
  realtime_model_explicit: true, correction_model_explicit: true, errors: [],
};
const official = "https://api.deepseek.com";

afterEach(() => vi.unstubAllGlobals());

async function editConnection() {
  const writes: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.startsWith("/providers/llm/probe")) {
      return Response.json({ detail: { message: "本地代理地址连接失败，请检查代理或移除 LLM_GATEWAY_PROXY_URL" } }, { status: 502 });
    }
    if (url === "/providers/status") {
      const model = writes.at(-1)?.model ?? relay.model;
      const lane = {
        configured: true, enabled: true, model, model_source: "general_model_fallback",
        transport: "text", circuit_status: "not_applicable", circuit: null, admission_group: null,
        active_count: null, pending_count: null, max_active: null,
        probe_scope: "not_probed", probe_status: "not_run", last_result: null,
      };
      return Response.json({
        configured: true, runtime_synced: true, probe_status: "not_run", model, realtime_model: model,
        provider_lanes: { correction: lane },
      });
    }
    if (url === "/providers/config" && init?.method === "PUT") {
      const { base_url, model, realtime_model, correction_model, api_style } = JSON.parse(String(init.body));
      writes.push({ base_url, model, realtime_model, correction_model, api_style });
      return Response.json({
        ...relay, base_url, model, api_style, realtime_model: realtime_model ?? model,
        correction_model: correction_model ?? model, realtime_model_explicit: !!realtime_model,
        correction_model_explicit: !!correction_model,
      });
    }
    return Response.json(url === "/providers/config" ? relay : {});
  });
  const user = userEvent.setup();
  render(<ProviderSettingsControl />);
  await user.click(screen.getByRole("button", { name: "打开 AI 设置" }));
  const ui = within(await screen.findByRole("dialog", { name: "AI 设置" }));
  await user.click(await ui.findByRole("button", { name: "编辑连接" }));
  const change = (label: string, value: string) => fireEvent.change(ui.getByLabelText(label), { target: { value } });
  const save = async () => {
    await user.click(ui.getByRole("button", { name: "保存配置" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    return writes[0];
  };
  return { ui, user, change, save };
}

describe("provider origin isolation", () => {
  it("removes collapsed relay overrides and sends explicit nulls on switching to DeepSeek", async () => {
    const { ui, change, save } = await editConnection();
    change("API Key", crypto.randomUUID());
    change("服务地址（Base URL）", official);
    expect(ui.getByLabelText("API Key")).toHaveValue("");
    change("模型", "deepseek-flash");
    change("API Key", crypto.randomUUID());
    expect(await save()).toEqual({
      base_url: official, model: "deepseek-flash", realtime_model: null,
      correction_model: null, api_style: "chat_completions",
    });
  });

  it("shows the reset fields and accepts intentional new overrides and Responses", async () => {
    const { ui, user, change, save } = await editConnection();
    change("服务地址（Base URL）", "https://another.example/v1");
    await user.click(ui.getByText("高级设置"));
    expect(ui.getByLabelText("实时模型（可选）")).toHaveValue("");
    expect(ui.getByLabelText("转写校正模型（可选）")).toHaveValue("");
    expect(ui.getByLabelText("接口协议")).toHaveValue("chat_completions");
    change("模型", "new-main");
    change("API Key", crypto.randomUUID());
    change("接口协议", "responses");
    change("实时模型（可选）", "new-live");
    change("转写校正模型（可选）", "new-fix");
    change("服务地址（Base URL）", "https://another.example/v2");
    expect(await save()).toMatchObject({
      model: "new-main", realtime_model: "new-live", correction_model: "new-fix", api_style: "responses",
    });
  });

  it("preserves the protocol and both model overrides for a same-origin path change", async () => {
    const { change, save } = await editConnection();
    change("服务地址（Base URL）", "https://RELAY.example:443/v2");
    expect(await save()).toMatchObject({
      realtime_model: "gpt-6-sol", correction_model: "gpt-6-sol", api_style: "responses",
    });
  });
});

it("reloads lane diagnostics from the new provider after saving", async () => {
  const { ui, user, change, save } = await editConnection();
  await user.click(ui.getByText("诊断与用量"));
  expect(await ui.findByText(/· gpt-6-sol/)).toBeVisible();
  change("服务地址（Base URL）", official);
  change("模型", "deepseek-flash");
  change("API Key", crypto.randomUUID());
  await save();
  expect(await ui.findByText(/· deepseek-flash/)).toBeVisible();
  expect(ui.queryByText(/gpt-6-sol/)).toBeNull();
});

it("shows the actionable proxy failure returned by the text probe", async () => {
  const { ui, user } = await editConnection();
  await user.click(ui.getByRole("button", { name: "测试连接" }));
  expect(await ui.findByRole("alert")).toHaveTextContent("本地代理地址连接失败，请检查代理或移除 LLM_GATEWAY_PROXY_URL");
});
