import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { TranscriptSegment } from "../../domain/events";
import { createInitialMeetingState, meetingReducer } from "../../domain/reducer";
import { ReviewWorkspace } from "./ReviewWorkspace";

function segment(sequence: number, status: string, error: string | null = null): TranscriptSegment {
  const raw = `保留的识别原文 ${sequence}`;
  return {
    meetingId: "correction-review", segmentId: `s${sequence}`, finalId: `f${sequence}`, transcriptSeq: sequence,
    text: raw, normalizedText: status === "changed" ? `已校对内容 ${sequence}` : raw,
    revision: status === "changed" ? 2 : 1, evidenceHash: `hash-${sequence}`,
    startedAtMs: sequence * 1000, endedAtMs: sequence * 1000 + 900,
    createdAtMs: sequence * 1000, updatedAtMs: sequence * 1000 + 950,
    correctionStatus: status, correctionErrorClass: error,
  };
}
function show(segments: TranscriptSegment[], availability = "closed") {
  const initial = createInitialMeetingState("correction-review");
  const state = { ...initial, runtime: { ...initial.runtime, phase: "ended" as const },
    diagnostics: { correction_availability: { state: availability } },
    fullTranscriptState: "ready" as const, fullTranscript: segments };
  const retry = vi.fn().mockResolvedValue(undefined);
  const reload = vi.fn(); const refresh = vi.fn().mockResolvedValue(undefined);
  const props = { state, onReloadTranscript: reload, onReloadAudio: vi.fn(),
    onExport: vi.fn().mockResolvedValue(undefined), onRetryTranscriptCorrection: retry, onRefresh: refresh };
  const view = render(<ReviewWorkspace {...props} />);
  return { ...view, retry, reload, refresh, state, props };
}

describe("review correction coverage and final segment reasons", () => {
  it.each([9001, 9000])("settles all six segments on the same tab when only the correction clock advances to %s", (completedAt) => {
    const previous = Array.from({ length: 6 }, (_, i) => ({
      ...segment(i + 1, i === 5 ? "processing" : "no_change"), correctionUpdatedAtMs: 9000,
    }));
    const view = show(previous);
    const inProgress = { ...view.state, lastSeq: 42, segments: previous };
    expect(screen.queryByText(/已校对 5/)).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "会议文字" }));
    expect(screen.getByText(/已校对 5\/6 段，剩余 1 段处理中/)).toBeVisible();
    const completed = previous.map((row) => ({ ...row, correctionStatus: "no_change",
      correctionAfterText: row.normalizedText, correctionUpdatedAtMs: completedAt }));
    const received = meetingReducer(inProgress, { type: "snapshot.received",
      snapshot: { ...inProgress, lastSeq: 43, segments: completed }, receivedAtMs: 10000 });
    expect(received.segments[5].correctionStatus).toBe("no_change");
    const delayedPage = meetingReducer(received, { type: "transcript.received", segments: previous });
    expect(delayedPage.fullTranscript[5]).toMatchObject({
      correctionStatus: "no_change", correctionAfterText: completed[5].normalizedText, correctionUpdatedAtMs: completedAt,
    });
    view.rerender(<ReviewWorkspace {...view.props} state={delayedPage} />);
    expect(screen.queryByText(/剩余 1 段处理中/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "重试 AI 校对" })).not.toBeInTheDocument();
  });

  it("shows actual 14/437 valid coverage and mixed final reasons without treating 423 segments as timeout batches", async () => {
    const segments = Array.from({ length: 437 }, (_, index) => segment(index + 1,
      index < 7 ? "changed" : index < 14 ? "no_change" : "failed_preserved_original",
      index < 14 ? null : index < 432 ? "correction_not_evaluated" : index < 436 ? "provider_timeout" : "correction_speech_mode_changed"));
    const before = JSON.stringify(segments);
    const { retry, reload, refresh, state } = show(segments);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("已校对 14/437 段");
    expect(alert).toHaveTextContent("418 段未取得有效校对结果");
    expect(alert).toHaveTextContent("4 段响应超时");
    expect(alert).toHaveTextContent("1 段未通过原意校验");
    expect(alert).toHaveTextContent("原始识别文字已保留");
    expect(alert).toHaveTextContent("部分文字仍为原始 ASR");
    expect(alert).not.toHaveTextContent("有 423 段校对失败。远程语义校对响应超时");
    expect(alert).not.toHaveTextContent(/423.*超时|73|批次|未执行|没有调用|未调用/);
    expect(retry).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "重试 AI 校对" }));
    await waitFor(() => expect(retry).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(reload).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(state.fullTranscript)).toBe(before);
    fireEvent.click(screen.getByRole("tab", { name: "会议文字" }));
    expect(screen.getByText("部分已校对（14/437）")).toBeVisible();
    expect(screen.queryByText("原始 ASR（校对失败）")).not.toBeInTheDocument();
    expect(screen.getByText(/^已校对内容 1已校对内容 2/)).toBeVisible();
    expect(screen.getByText(/保留的识别原文 437/)).toBeVisible();
  });

  it.each([
    ["correction_provider_rates_not_configured", "2 段因 Provider 未配置价格费率未执行"],
    ["correction_provider_budget_exhausted", "2 段因本轮校对预算已用尽未执行"],
    ["provider_timeout", "2 段响应超时"],
    ["TimeoutError", "2 段响应超时"],
    ["deadline_exceeded", "2 段响应超时"],
    ["correction_speech_mode_changed", "2 段未通过原意校验"],
    ["correction_meeting_fact_changed", "2 段未通过原意校验"],
    ["correction_batch_mapping_invalid", "2 段校对结果无法与原文段落对应"],
    ["correction_batch_marker_in_text", "2 段校对结果含有分段标记"],
    ["correction_text_similarity_too_low", "2 段校对结果与原文差异过大"],
    ["correction_length_ratio_out_of_bounds", "2 段校对结果与原文差异过大"],
    ["correction_empty_text", "2 段校对未取得有效正文"],
    ["correction_empty_semantic_text", "2 段校对未取得有效正文"],
    ["correction_result_rejected", "2 段校对结果未通过校验"],
    ["correction_terminology_changed_after_response", "2 段校对期间术语发生变化"],
    ["correction_usage_record_failed", "2 段校对用量记录失败"],
    ["correction_post_response_failed", "2 段校对结果在本地处理时失败"],
  ])("keeps a homogeneous known reason scoped to the affected segments (%s)", (error, message) => {
    show([segment(1, "failed_preserved_original", error), segment(2, "failed_preserved_original", error)]);
    expect(screen.getByRole("alert")).toHaveTextContent("已校对 0/2 段");
    expect(screen.getByRole("alert")).toHaveTextContent(message);
    expect(screen.getByRole("alert")).toHaveTextContent("当前文字是原始 ASR");
    expect(screen.getByRole("button", { name: "重试 AI 校对" })).toBeEnabled();
  });

  it.each([null, "unrecognized_internal_detail"])("does not let one timeout hide an unknown affected segment (%s)", (error) => {
    show([segment(1, "failed_preserved_original", "provider_timeout"), segment(2, "failed_preserved_original", error)]);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("1 段响应超时");
    expect(alert).toHaveTextContent("1 段失败原因未明确");
    expect(alert).not.toHaveTextContent("远程语义校对响应超时");
    expect(alert).not.toHaveTextContent("unrecognized_internal_detail");
  });

  it("does not use a rate or budget refusal as the explanation for generic final results", () => {
    show([segment(1, "no_change"), segment(2, "failed_preserved_original", "correction_not_evaluated"),
      segment(3, "failed_preserved_original", "correction_provider_rates_not_configured"),
      segment(4, "failed_preserved_original", "correction_provider_budget_exhausted")]);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("已校对 1/4 段");
    expect(alert).toHaveTextContent("1 段未取得有效校对结果");
    expect(alert).toHaveTextContent("1 段因 Provider 未配置价格费率未执行");
    expect(alert).toHaveTextContent("1 段因本轮校对预算已用尽未执行");
    expect(alert).not.toHaveTextContent("远程语义校对未执行：");
  });

  it("shows saved text without an error when cloud correction was disabled", () => {
    show([segment(1, "failed_preserved_original", "correction_disabled_by_setting")]);
    expect(screen.queryByText("本场未开启大模型校对")).toBeNull();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "会议文字" }));
    expect(screen.getByText("保留的识别原文 1")).toBeVisible();
  });

  it.each([
    ["disabled", "correction_disabled_by_setting"],
    ["disabled", "provider_timeout"],
    ["unconfigured", "provider_timeout"],
  ])("checks the current %s availability when the original result was %s", async (availability, error) => {
    const affected = segment(2, "failed_preserved_original", error);
    const skipped = error === "correction_disabled_by_setting";
    const view = show(skipped ? [affected] : [segment(1, "no_change"), affected], availability);
    expect(screen.queryByText("本场未开启大模型校对")).toBeNull();
    if (availability === "disabled") {
      expect(screen.queryByRole("button", { name: "重试 AI 校对" })).toBeNull();
      expect(screen.queryByText(/右上角.*AI 设置/)).toBeNull();
      expect(screen.queryByRole("alert")).toBeNull();
    } else {
      const blocked = screen.getByRole("button", { name: "重试 AI 校对" });
      expect(blocked).toBeDisabled();
      expect(screen.getByText(/右上角.*AI 设置/)).toBeVisible();
      fireEvent.click(blocked);
    }
    expect(view.retry).not.toHaveBeenCalled();
    view.rerender(<ReviewWorkspace {...view.props} state={{ ...view.state,
      diagnostics: { correction_availability: { state: "closed" } } }} />);
    if (skipped) fireEvent.click(screen.getByRole("tab", { name: "会议文字" }));
    const button = screen.getByRole("button", { name: skipped ? "校对会议文字" : "重试 AI 校对" });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    await waitFor(() => expect(view.retry).toHaveBeenCalledTimes(1));
  });

  it("does not hide failed final reasons while other segments are still processing", () => {
    const { retry } = show([segment(1, "changed"), segment(2, "processing"),
      segment(3, "failed_preserved_original", "provider_timeout")]);
    expect(screen.getByText(/已校对 1\/3 段，剩余 1 段处理中/)).toHaveTextContent("1 段响应超时");
    expect(screen.getByRole("button", { name: "重试 AI 校对" })).toBeDisabled();
    expect(retry).not.toHaveBeenCalled();
  });

  it.each([
    [{ reason: "queued", segmentCount: 1 }, "已提交 1 段文字重新校对。"],
    [{ reason: "in_flight", segmentCount: 0 }, "已有校对任务正在处理本场文字。"],
    [{ reason: "no_retryable_segments", segmentCount: 0 }, "本场目前没有需要重试的文字。"],
  ] as const)("shows the actual retry receipt", async (receipt, message) => {
    const view = show([segment(1, "failed_preserved_original", "provider_timeout")]);
    view.retry.mockResolvedValue(receipt);
    fireEvent.click(screen.getByRole("button", { name: "重试 AI 校对" }));
    expect(await screen.findByText(message)).toBeVisible();
  });

  it("replaces the submission receipt with the final correction count", async () => {
    const view = show([segment(1, "no_change"), segment(2, "failed_preserved_original", "provider_timeout")]);
    view.retry.mockResolvedValue({ reason: "queued", segmentCount: 1 });
    fireEvent.click(screen.getByRole("button", { name: "重试 AI 校对" }));
    expect(await screen.findByText("已提交 1 段文字重新校对。")).toBeVisible();
    view.rerender(<ReviewWorkspace {...view.props} state={{ ...view.state,
      fullTranscript: [segment(1, "no_change"), segment(2, "no_change")] }} />);
    expect(screen.getByText("已校对 2/2 段。")).toBeVisible();
    expect(screen.queryByText("已提交 1 段文字重新校对。")).not.toBeInTheDocument();
  });
});
