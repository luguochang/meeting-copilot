import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { RecordingBar } from "./RecordingBar";
import type { BrowserMicrophoneState } from "./useBrowserMicrophone";

function bar(patch: Partial<BrowserMicrophoneState>) {
  const input: BrowserMicrophoneState = {
    phase: "recording", asrReady: true, elapsedMs: 10_000, activePartial: null, error: null,
    statusMessage: "", droppedFrames: 0, inputLevel: 0.1, ...patch,
  };
  return <RecordingBar input={input} elapsed="00:10" tone="normal" weak={false}
    asr={{ state: "active", label: "", level: null, detail: null }} onDetails={vi.fn()} />;
}

it("shows the actual single source and never paints silence as input", () => {
  const { rerender } = render(bar({ webAudioMode: "meeting_audio", inputLevel: 0 }));
  expect(screen.getByText("仅电脑声音")).toBeVisible();
  expect(screen.getByRole("meter", { name: "输入音量" })).toHaveAttribute("aria-valuenow", "0");
  rerender(bar({ webAudioMode: "microphone" }));
  expect(screen.getByText("仅麦克风")).toBeVisible();
  expect(screen.getByRole("meter")).toHaveAttribute("aria-valuenow", "45");
});

it("distinguishes a silent display from a live microphone and removes ended channels", () => {
  const dual = { webAudioMode: "mic_and_meeting_audio", sourceLevels: { microphone: 0.12, display: 0 } } as const;
  const { rerender } = render(bar(dual));
  expect(screen.getByText("麦克风 + 电脑声音")).toBeVisible();
  expect(screen.getByRole("meter", { name: "麦克风音量" })).toHaveAttribute("aria-valuenow", "54");
  expect(screen.getByRole("meter", { name: "电脑声音音量" })).toHaveAttribute("aria-valuenow", "0");
  rerender(bar({ ...dual, micEnded: true }));
  expect(screen.getByText(/仅录制电脑声音/)).toBeVisible();
  expect(screen.getByRole("meter")).toHaveAttribute("aria-label", "输入音量");
  rerender(bar({ ...dual, shareEnded: true }));
  expect(screen.getByText(/继续录制麦克风/)).toBeVisible();
  rerender(bar({ ...dual, micEnded: true, shareEnded: true }));
  expect(screen.getByText("收音已中断")).toBeVisible();
  expect(screen.queryByRole("meter")).toBeNull();
});
