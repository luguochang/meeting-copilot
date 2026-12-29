import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { getModelCatalog, type ModelCatalog } from "../../api/models";
import { ProductNavigation } from "../../components/ProductNavigation";
import { QuickStartCard } from "./QuickStartCard";

vi.mock("../../api/models", () => ({ getModelCatalog: vi.fn() }));

const catalog = (status: string) => ({ model: { status } } as ModelCatalog);
const props = { aiReady: false, hasMeeting: false, onConfigure: vi.fn(), onModels: vi.fn(), onStart: vi.fn() };
beforeEach(() => {
  localStorage.clear();
  vi.mocked(getModelCatalog).mockResolvedValue(catalog("not_installed"));
});
afterEach(() => { vi.clearAllMocks(); localStorage.clear(); });

it("opens all three setup actions and remembers a manual collapse across visits", async () => {
  const user = userEvent.setup();
  const { unmount } = render(<QuickStartCard {...props} />);
  for (const [name, click] of [
    [/安装本地语音模型/, props.onModels], [/配置 AI 服务/, props.onConfigure], [/开始首场会议/, props.onStart],
  ] as const) {
    await user.click(screen.getByRole("button", { name }));
    expect(click).toHaveBeenCalledTimes(1);
  }
  await user.click(screen.getByRole("button", { name: /3 步快速上手/ }));
  unmount();
  render(<QuickStartCard {...props} />);
  expect(screen.queryByText("安装本地语音模型")).toBeNull();
  await user.click(screen.getByRole("button", { name: /3 步快速上手/ }));
  expect(screen.getByText(/不配置也能本地转写/)).toBeVisible();
});

it("accepts only ready as installed, updates on focus and automatically collapses all-complete progress", async () => {
  const { rerender } = render(<QuickStartCard {...props} />);
  await screen.findByText("已完成 0 / 3");
  vi.mocked(getModelCatalog).mockResolvedValue(catalog("ready"));
  await act(async () => { fireEvent.focus(window); });
  expect(await screen.findByText("已完成 1 / 3")).toBeVisible();
  rerender(<QuickStartCard {...props} aiReady />);
  expect(screen.getByText("已完成 2 / 3")).toBeVisible();
  rerender(<QuickStartCard {...props} aiReady hasMeeting />);
  const toggle = screen.getByRole("button", { name: /3 步快速上手/ });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(toggle);
  expect(document.querySelectorAll(".quick-start .is-complete")).toHaveLength(3);
  vi.mocked(getModelCatalog).mockResolvedValue(catalog("failed"));
  fireEvent.focus(window);
  await waitFor(() => expect(document.querySelectorAll(".step-index.is-complete")).toHaveLength(2));
});

it("opens all four v1.2 guide topics and closes with Escape", async () => {
  const user = userEvent.setup();
  render(<ProductNavigation active="meetings" />);
  await user.click(screen.getByRole("button", { name: "使用指引" }));
  const dialog = within(screen.getByRole("dialog", { name: "使用指引" }));
  const contents = within(dialog.getByRole("navigation", { name: "指引目录" }));
  expect(contents.getAllByRole("button")).toHaveLength(4);
  expect(contents.getByText("快速开始")).toHaveAttribute("aria-pressed", "true");
  expect(dialog.getByText(/导入本地模型包/)).toBeVisible();
  expect(dialog.getByText("deepseek-flash")).toBeVisible();
  expect(dialog.getByText(/Responses/)).toBeVisible();
  expect(dialog.getByText(/保存配置.*测试连接/)).toBeVisible();
  await user.click(contents.getByText("麦克风与双路收音"));
  expect(dialog.getByText(/戴耳机/)).toBeVisible();
  expect(dialog.getByText(/麦克风 \+ 电脑声音/)).toBeVisible();
  expect(dialog.getByText(/腾讯会议.*Zoom/)).toBeVisible();
  await user.click(contents.getByText("实时副驾与划词解释"));
  expect(dialog.getByText(/会中建议与问答/)).toBeVisible();
  expect(dialog.getByText(/划选/)).toBeVisible();
  await user.click(contents.getByText("笔记与项目资料闭环"));
  expect(dialog.getByText(/归档到项目/)).toBeVisible();
  expect(dialog.getByText(/为此项目开始会议/)).toBeVisible();
  expect(dialog.getByRole("link")).toHaveAttribute("href", "https://github.com/luguochang/meeting-copilot/issues");
  expect(dialog.getByText(/导出脱敏诊断包/)).toBeVisible();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
});
