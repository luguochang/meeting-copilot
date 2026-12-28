import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ImportJob } from "../../domain/events";
import { ImportRecordingDialog } from "./ImportRecordingDialog";

function job(overrides: Partial<ImportJob> = {}): ImportJob {
  return {
    id: "import-job-1",
    meetingId: "import-meeting-1",
    status: "pending",
    stage: "reading",
    progress: 5,
    errorClass: null,
    errorMessage: null,
    retryable: false,
    updatedAtMs: 1,
    ...overrides,
  };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("ImportRecordingDialog", () => {
  it("guides the user to install the lightweight model before selecting a recording", async () => {
    const user = userEvent.setup();
    const message = "请先在「离线能力」下载或导入 128 MB 轻量语音模型，再导入录音。";
    const readiness = { getImportReadiness: vi.fn().mockResolvedValue({
      state: "unavailable", reason: "sherpa_model_missing", message,
    }) };
    render(<ImportRecordingDialog open onClose={vi.fn()} onOpenMeeting={vi.fn()} onReadImportJob={vi.fn()}
      onRetryImport={vi.fn()} onImport={vi.fn()} readinessApi={readiness} />);
    expect(await screen.findByText(message)).toBeVisible();
    await user.upload(screen.getByLabelText("选择要导入的录音文件"), new File(["sample"], "会议.mp3"));
    expect(await screen.findByText(message)).toBeVisible();
    expect(screen.getByRole("button", { name: "开始导入" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "保存原件，稍后转写" })).toBeEnabled();
    readiness.getImportReadiness.mockResolvedValueOnce({ state: "ready", message: "转写可用" });
    await user.click(screen.getByRole("button", { name: "重新检查文件转写" }));
    expect(await screen.findByText("转写可用")).toBeVisible();
    expect(screen.getByRole("button", { name: "开始导入" })).toBeEnabled();
  });

  it("checks the model on open and the selected format after choosing a file and can save the original during a pending or failed check", async () => {
    const user = userEvent.setup();
    let complete!: (value: {state: string; message: string}) => void;
    const readiness = { getImportReadiness: vi.fn().mockResolvedValueOnce({ state: "ready", message: "可用" })
      .mockImplementationOnce(() => new Promise((resolve) => { complete = resolve; }))
      .mockRejectedValueOnce(new Error("状态查询失败")) };
    const onImport = vi.fn().mockResolvedValue({ meetingId: "import-meeting-1", job: job({ status: "deferred" }) });
    render(<ImportRecordingDialog open onClose={vi.fn()} onOpenMeeting={vi.fn()} onReadImportJob={vi.fn()}
      onRetryImport={vi.fn()} onImport={onImport} readinessApi={readiness} />);
    expect(readiness.getImportReadiness).toHaveBeenCalledWith("wav", expect.any(AbortSignal));
    await user.upload(screen.getByLabelText("选择要导入的录音文件"), new File(["one"], "第一.wav"));
    expect(screen.getByRole("button", { name: "保存原件，稍后转写" })).toBeEnabled();
    const second = new File(["two"], "第二.mp3");
    await user.upload(screen.getByLabelText("选择要导入的录音文件"), second);
    expect(await screen.findByText(/暂时无法检查本机文件转写能力/)).toBeVisible();
    expect(readiness.getImportReadiness).toHaveBeenLastCalledWith("mp3", expect.any(AbortSignal));
    await act(async () => complete({ state: "ready", message: "旧文件检查结果" }));
    expect(screen.queryByText("旧文件检查结果")).toBeNull();
    await user.click(screen.getByRole("button", { name: "保存原件，稍后转写" }));
    expect(onImport).toHaveBeenCalledWith(second, "第二", true);
    expect(screen.getByRole("status")).toHaveTextContent("原件已保存，等待转写");
  });
  it("does not report background processing for a terminated import without a stored error message", async () => {
    const user = userEvent.setup();
    render(<ImportRecordingDialog open onClose={vi.fn()} onOpenMeeting={vi.fn()} onReadImportJob={vi.fn()} onRetryImport={vi.fn()}
      onImport={vi.fn().mockResolvedValue({ meetingId: "import-meeting-1", job: job({ status: "cancelled" }) })} />);
    await user.upload(screen.getByLabelText("选择要导入的录音文件"), new File(["sample"], "会议.wav"));
    await user.click(screen.getByRole("button", { name: "开始导入" }));
    expect(await screen.findByText("录音导入需要处理")).toBeVisible();
    expect(screen.getByRole("status")).not.toHaveTextContent("后台任务会继续运行");
  });
  it("does not allow Escape or close controls to interrupt an active upload", async () => {
    let resolveImport!: (value: { meetingId: string; job: ImportJob }) => void;
    const importing = new Promise<{ meetingId: string; job: ImportJob }>((resolve) => {
      resolveImport = resolve;
    });
    const onClose = vi.fn();
    const user = userEvent.setup();
    render(
      <ImportRecordingDialog
        open
        onClose={onClose}
        onImport={vi.fn().mockReturnValue(importing)}
        onReadImportJob={vi.fn()}
        onRetryImport={vi.fn()}
        onOpenMeeting={vi.fn()}
      />,
    );

    await user.upload(
      screen.getByLabelText("选择要导入的录音文件"),
      new File([new Uint8Array(16)], "会议.wav", { type: "audio/wav" }),
    );
    await user.click(screen.getByRole("button", { name: "开始导入" }));
    for (const closeButton of screen.getAllByRole("button", { name: "关闭录音导入" })) {
      expect(closeButton).toBeDisabled();
    }
    expect(screen.getByRole("button", { name: "取消" })).toBeDisabled();

    await user.keyboard("{Escape}");
    expect(onClose).not.toHaveBeenCalled();

    resolveImport({ meetingId: "import-meeting-1", job: job() });
    await waitFor(() => expect(screen.getByRole("button", { name: "返回会议列表" })).toBeEnabled());
  });

  it("keeps reading the durable background job and shows its real stage", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let resolveCompleted!: (value: ImportJob) => void;
    const completed = new Promise<ImportJob>((resolve) => {
      resolveCompleted = resolve;
    });
    const onReadImportJob = vi.fn()
      .mockResolvedValueOnce(job({ status: "running", stage: "transcribing", progress: 62 }))
      .mockReturnValue(completed);
    const onImport = vi.fn().mockResolvedValue({
      meetingId: "import-meeting-1",
      job: job(),
    });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(
      <ImportRecordingDialog
        open
        onClose={vi.fn()}
        onImport={onImport}
        onReadImportJob={onReadImportJob}
        onRetryImport={vi.fn()}
        onOpenMeeting={vi.fn()}
      />,
    );

    await user.upload(
      screen.getByLabelText("选择要导入的录音文件"),
      new File([new Uint8Array(16)], "技术评审.m4a", { type: "audio/mp4" }),
    );
    await user.click(screen.getByRole("button", { name: "开始导入" }));

    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("本地中文转写 · 62%"));
    expect(within(screen.getByLabelText("录音导入进度")).getByText("本地中文转写").closest("li"))
      .toHaveClass("is-active");

    await act(async () => vi.advanceTimersByTimeAsync(2_000));
    await act(async () => resolveCompleted(job({ status: "succeeded", stage: "completed", progress: 100 })));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("录音导入完成"));
    expect(onReadImportJob).toHaveBeenCalledWith("import-meeting-1");
  });

  it("retries a preserved failed import from the same dialog", async () => {
    const onRetryImport = vi.fn().mockResolvedValue(job({ status: "pending", stage: "reading", progress: 0 }));
    const user = userEvent.setup();
    render(
      <ImportRecordingDialog
        open
        onClose={vi.fn()}
        onImport={vi.fn().mockResolvedValue({
          meetingId: "import-meeting-1",
          job: job({
            status: "failed",
            stage: "transcribing",
            progress: 45,
            errorClass: "file_asr_component_missing",
            errorMessage: "本地文件转写组件未安装，原始录音已保留。",
            retryable: true,
          }),
        })}
        onReadImportJob={vi.fn()}
        onRetryImport={onRetryImport}
        onOpenMeeting={vi.fn()}
      />,
    );

    await user.upload(
      screen.getByLabelText("选择要导入的录音文件"),
      new File([new Uint8Array(16)], "失败样本.wav", { type: "audio/wav" }),
    );
    await user.click(screen.getByRole("button", { name: "开始导入" }));
    expect(await screen.findByText("本地文件转写组件未安装，原始录音已保留。")).toBeVisible();

    await user.click(screen.getByRole("button", { name: "重试导入" }));
    await waitFor(() => expect(onRetryImport).toHaveBeenCalledWith("import-meeting-1"));
    expect(screen.getByRole("status")).toHaveTextContent("读取文件 · 0%");
  });
});
