import { fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MeetingSpeaker, SemanticParagraph, TranscriptSegment } from "../../domain/events";
import { TranscriptPane } from "./TranscriptPane";
import { parseMeetingSnapshot } from "../../api/schema";

afterEach(() => vi.unstubAllGlobals());

function segment(
  id: string,
  transcriptSeq: number,
  text: string,
  startedAtMs: number,
  endedAtMs: number,
): TranscriptSegment {
  return {
    meetingId: "meeting-transcript",
    segmentId: id,
    finalId: `final-${id}`,
    transcriptSeq,
    text,
    normalizedText: text,
    startedAtMs,
    endedAtMs,
    revision: 1,
    evidenceHash: `hash-${id}`,
    createdAtMs: endedAtMs,
    updatedAtMs: endedAtMs,
  };
}

const baseProps = {
  archivedTranscript: "",
  archivedSegmentCount: 0,
  activePartial: null,
  connection: "live",
};

it("labels overlapping live inputs by device and never attributes a single mixed recording to me", () => {
  const local = { ...segment("a", 1, "周三开放。", 10, 900), sourceTrack: "microphone" as const };
  const remote = { ...segment("b", 2, "周二检查。", 20, 700), sourceTrack: "system_audio" as const };
  const view = render(<TranscriptPane {...baseProps} segments={[local, remote]} />);
  expect(screen.getByText("麦克风")).toBeVisible();
  expect(screen.getByText("电脑声音")).toBeVisible();
  view.rerender(<TranscriptPane {...baseProps} segments={[local]} />);
  expect(screen.queryByText("我")).toBeNull();
  expect(screen.queryByText("麦克风")).toBeNull();
});

function meetingSpeaker(
  speakerId: string,
  speakerLabel: string,
  labelSource: "auto" | "user" = "auto",
): MeetingSpeaker {
  return {
    meetingId: "meeting-transcript",
    speakerId,
    speakerLabel,
    labelSource,
    labelLocked: labelSource === "user",
    ordinal: 1,
    createdAtMs: 1,
    updatedAtMs: 1,
  };
}

describe("TranscriptPane", () => {
  it("keeps new saved text readable before paragraph catch-up and separates a growing draft", () => {
    const checkpoints = [segment("old", 1, "已经保存的讨论。", 0, 1_000),
      { ...segment("new", 2, "新发言的识别原文。", 1_200, 2_000), correctionStatus: "pending" as const }];
    const props = { ...baseProps, segments: checkpoints, semanticParagraphs: [{
      meetingId: "meeting-transcript", paragraphId: "old-paragraph", revision: 1,
      text: checkpoints[0].text, startMs: 0, endMs: 1_000, status: "stable" as const,
      checkpointIds: ["old"], createdAtMs: 1_000, updatedAtMs: 1_000,
    }] };
    const view = render(<TranscriptPane {...props} activePartial={{ segmentId: "draft",
      text: "仍在识别的长草稿", startedAtMs: 2_100, endedAtMs: 3_000, updatedAtMs: 3_000 }} />);
    const body = screen.getByTestId("transcript-scroll");
    expect(within(body).getByText("已经保存的讨论。")).toBeVisible();
    expect(within(body).getByText("新发言的识别原文。")).toBeVisible();
    expect(screen.getByText("2 段已保存")).toBeVisible();
    expect(screen.queryByText("识别原文", { exact: true })).not.toBeInTheDocument();
    expect(screen.queryByText("等待校对")).not.toBeInTheDocument();
    expect(body).not.toContainElement(screen.getByLabelText("未确认识别草稿"));
    view.rerender(<TranscriptPane {...props} activePartial={{ segmentId: "draft",
      text: "草稿继续变化", startedAtMs: 2_100, endedAtMs: 4_000, updatedAtMs: 4_000 }} />);
    expect(within(body).getByText("新发言的识别原文。")).toBeVisible();
  });
  it.each(["semantic", "merged"])("keeps incomplete correction visible in a mixed %s paragraph", async (projection) => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ enabled: true })));
    const checkpoints: TranscriptSegment[] = [
      { ...segment("verified", 1, "权益先到账。", 0, 1_000), correctionStatus: "changed" },
      { ...segment("raw", 2, "通知的时间需要核对。", 1_200, 2_000), correctionStatus: "failed_preserved_original" },
    ];
    const paragraphs: SemanticParagraph[] = [{
      meetingId: "meeting-transcript", paragraphId: "mixed", revision: 1,
      text: "权益先到账。通知的时间需要核对。", startMs: 0, endMs: 2_000,
      status: "stable", checkpointIds: ["verified", "raw"], createdAtMs: 2_000, updatedAtMs: 2_000,
    }];
    const { rerender } = render(<TranscriptPane {...baseProps} segments={checkpoints}
      semanticParagraphs={projection === "semantic" ? paragraphs : []} mergeSegments />);
    expect(await screen.findByText("校对未完成")).toBeVisible();
    expect(screen.queryByText("已校对", { exact: true })).not.toBeInTheDocument();
    rerender(<TranscriptPane {...baseProps} segments={[
      checkpoints[0], { ...checkpoints[1], correctionStatus: "pending" },
    ]} semanticParagraphs={projection === "semantic" ? paragraphs : []} mergeSegments />);
    expect(screen.queryByText("校对未完成")).not.toBeInTheDocument();
    expect(screen.queryByText("已校对")).not.toBeInTheDocument();
    rerender(<TranscriptPane {...baseProps} segments={[
      checkpoints[0], { ...checkpoints[1], correctionStatus: "no_change" },
    ]} semanticParagraphs={projection === "semantic" ? paragraphs : []} mergeSegments />);
    expect(screen.getByText("已校对", { exact: true })).toBeVisible();
    expect(screen.queryByText("部分已校对，仍有原文")).not.toBeInTheDocument();
  });
  it("does not borrow the aggregate span of a later checkpoint to hide a growing tail", () => {
    render(<TranscriptPane {...baseProps} segments={[
      segment("same", 1, "已确认原句。", 1_000, 2_000),
      segment("later", 2, "另一个已确认片段。", 2_000, 6_000),
    ]} activePartial={{ segmentId: "same", text: "已确认原句。新增未确认尾部。",
      startedAtMs: 1_000, endedAtMs: 4_000, updatedAtMs: 7_000 }} />);
    expect(screen.getByLabelText("未确认识别草稿")).toHaveTextContent("新增未确认尾部。");
  });

  it("does not borrow a multi-checkpoint semantic paragraph aggregate span", () => {
    render(<TranscriptPane {...baseProps} segments={[
      segment("same", 1, "已确认原句。", 1_000, 2_000),
      segment("later", 2, "另一个已确认片段。", 2_000, 6_000),
    ]} semanticParagraphs={[{ meetingId: "meeting-transcript", paragraphId: "semantic-aggregate",
      revision: 1, text: "已确认原句。另一个已确认片段。", startMs: 1_000, endMs: 6_000,
      status: "stable", checkpointIds: ["same", "later"], createdAtMs: 7_000, updatedAtMs: 7_000,
    }]} activePartial={{ segmentId: "same", text: "已确认原句。新增未确认尾部。",
      startedAtMs: 1_000, endedAtMs: 4_000, updatedAtMs: 7_000 }} />);
    expect(screen.getByLabelText("未确认识别草稿")).toHaveTextContent("新增未确认尾部。");
  });

  it.each(["same", "different"])("keeps a parsed truncated prefix visible for %s identity", (id) => {
    const text = "甲".repeat(4_000);
    const partial = parseMeetingSnapshot({ meeting_id: "meeting-transcript", last_seq: 0,
      segments: [], suggestions: [], active_partial: { segment_id: id, text,
        started_at_ms: 1_000, ended_at_ms: 4_000, updated_at_ms: 7_000,
        text_truncated: true, source_text_characters: 5_000,
      } }).activePartial;
    render(<TranscriptPane {...baseProps} segments={[segment("same", 1, text, 1_000, 2_000)]}
      activePartial={partial} />);
    expect(screen.getByLabelText("未确认识别草稿")).toBeVisible();
  });

  it("still suppresses a truncated preview when its real same-id full span is covered", () => {
    const partial = parseMeetingSnapshot({ meeting_id: "meeting-transcript", last_seq: 0,
      segments: [], suggestions: [], active_partial: { segment_id: "same", text: "甲".repeat(4_000),
        started_at_ms: 1_000, ended_at_ms: 4_000, updated_at_ms: 7_000,
        text_truncated: true, source_text_characters: 5_000,
      } }).activePartial;
    render(<TranscriptPane {...baseProps} segments={[segment("same", 1, "已完成正式校对。", 1_000, 4_000)]}
      activePartial={partial} />);
    expect(screen.queryByLabelText("未确认识别草稿")).not.toBeInTheDocument();
  });

  it("keeps a same-segment partial tail beyond the durable span and text visible", () => {
    render(<TranscriptPane {...baseProps} segments={[segment("same", 1, "已确认原句。", 1_000, 2_000)]}
      activePartial={{ segmentId: "same", text: "已确认原句。新增尾部尚待处理。",
        startedAtMs: 1_000, endedAtMs: 4_000, updatedAtMs: 5_000 }} />);
    expect(screen.getByLabelText("未确认识别草稿")).toHaveTextContent("新增尾部尚待处理。");
  });

  it("hides a same-segment partial only when its known full span is committed", () => {
    render(<TranscriptPane {...baseProps} segments={[segment("same", 1, "已校对正式原句。", 1_000, 4_000)]}
      activePartial={{ segmentId: "same", text: "校对前的临时文字。", startedAtMs: 1_000,
        endedAtMs: 3_000, updatedAtMs: 5_000 }} />);
    expect(screen.queryByLabelText("未确认识别草稿")).not.toBeInTheDocument();
  });

  it("hides a known-span partial whose entire text is already committed", () => {
    render(<TranscriptPane {...baseProps} segments={[segment("same", 1, "完整确认的原句。", 1_000, 2_000)]}
      activePartial={{ segmentId: "same", text: "完整确认的原句。", startedAtMs: 1_000,
        endedAtMs: 4_000, updatedAtMs: 5_000 }} />);
    expect(screen.queryByLabelText("未确认识别草稿")).not.toBeInTheDocument();
  });

  it("retains the legacy same-id duplicate rule without a known end span", () => {
    render(<TranscriptPane {...baseProps} segments={[segment("same", 1, "正式原句。", 1_000, 2_000)]}
      activePartial={{ segmentId: "same", text: "旧浏览器未带跨度的草稿。",
        startedAtMs: 1_000, updatedAtMs: 5_000 }} />);
    expect(screen.queryByLabelText("未确认识别草稿")).not.toBeInTheDocument();
  });

  it("does not hide a different-id growing tail merely because it starts with durable text", () => {
    render(<TranscriptPane {...baseProps} segments={[segment("old", 1, "已确认的连续讨论。", 1_000, 2_000)]}
      activePartial={{ segmentId: "next", text: "已确认的连续讨论。后半句仍是草稿。",
        startedAtMs: 1_000, endedAtMs: 4_000, updatedAtMs: 5_000 }} />);
    expect(screen.getByLabelText("未确认识别草稿")).toHaveTextContent("后半句仍是草稿。");
  });

  it("shows a floating selection toolbar and preserves the selected evidence scope", async () => {
    const onSelectionChange = vi.fn();
    const onAskSelection = vi.fn();
    const onSaveSelection = vi.fn();
    render(
      <TranscriptPane
        {...baseProps}
        onSelectionChange={onSelectionChange}
        onAskSelection={onAskSelection}
        onSaveSelection={onSaveSelection}
        segments={[segment("s1", 1, "先确认发布窗口和负责人。", 0, 2_000)]}
      />,
    );

    const paragraph = screen.getByText("先确认发布窗口和负责人。", { selector: "p" });
    const textNode = paragraph.firstChild;
    expect(textNode).toBeTruthy();
    const range = document.createRange();
    range.setStart(textNode!, 0);
    range.setEnd(textNode!, 7);
    const browserSelection = window.getSelection();
    browserSelection?.removeAllRanges();
    browserSelection?.addRange(range);
    fireEvent.pointerUp(screen.getByTestId("transcript-scroll"));

    expect(await screen.findByRole("toolbar", { name: "选中文字操作" })).toBeVisible();
    expect(onSelectionChange).toHaveBeenCalledWith({
      text: "先确认发布窗口",
      segmentIds: ["s1"],
    });
    fireEvent.click(screen.getByRole("button", { name: "保存到笔记" }));
    expect(onSaveSelection).toHaveBeenCalledWith({ text: "先确认发布窗口", segmentIds: ["s1"] });
    fireEvent.click(screen.getByRole("button", { name: "提炼行动项" }));
    await waitFor(() => expect(onAskSelection).toHaveBeenCalledWith(
      { text: "先确认发布窗口", segmentIds: ["s1"] },
      "extract_action_items",
    ));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("toolbar", { name: "选中文字操作" })).toBeNull();
    expect(document.getElementById("segment-s1")).toHaveFocus();
    expect(onSelectionChange).toHaveBeenLastCalledWith(null);
  });

  it("assembles adjacent ASR checkpoints into readable natural paragraphs without repeating text", () => {
    render(
      <TranscriptPane
        {...baseProps}
        segments={[
          segment("s1", 1, "我们先确认发布范围，", 0, 2_000),
          segment("s2", 2, "然后安排灰度和回滚负责人。", 2_500, 5_000),
          segment("s3", 3, "第二个议题是数据库迁移。", 9_000, 11_000),
        ]}
      />,
    );

    const paragraphs = document.querySelectorAll(".transcript-segment");
    expect(paragraphs).toHaveLength(2);
    expect(paragraphs[0]).toHaveTextContent("我们先确认发布范围，然后安排灰度和回滚负责人。");
    expect(screen.getAllByText(/灰度和回滚负责人/)).toHaveLength(1);
    expect(paragraphs[1]).toHaveTextContent("第二个议题是数据库迁移。");
  });

  it("groups thirty seconds of uninterrupted speech in the only reading projection", () => {
    render(
      <TranscriptPane
        {...baseProps}
        segments={[
          segment("s1", 1, "我们先确认本次发布范围和主要负责人。", 0, 15_000),
          segment("s2", 2, "接下来讨论灰度指标以及异常时的回滚动作。", 15_000, 30_000),
        ]}
      />,
    );

    expect(document.querySelectorAll(".transcript-segment")).toHaveLength(1);
    expect(screen.getByText(/我们先确认本次发布范围.*接下来讨论灰度指标/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "逐句" })).not.toBeInTheDocument();
  });

  it("does not turn dense fifteen second checkpoints into singleton reading blocks", () => {
    render(
      <TranscriptPane
        {...baseProps}
        segments={[
          segment("s1", 1, "先说明当前问题。接着补充原因。最后说明影响。", 0, 15_000),
          segment("s2", 2, "继续讨论解决路径。然后确认约束。最后给出下一步。", 15_000, 30_000),
          segment("s3", 3, "第二个议题先说明背景。接着讨论风险。最后等待确认。", 30_000, 45_000),
        ]}
      />,
    );

    const paragraphs = document.querySelectorAll(".transcript-segment");
    expect(paragraphs).toHaveLength(2);
    expect(paragraphs[0]).toHaveTextContent("先说明当前问题");
    expect(paragraphs[0]).toHaveTextContent("继续讨论解决路径");
    expect(paragraphs[1]).toHaveTextContent("第二个议题先说明背景");
  });

  it("states that pending correction is showing raw recognition when AI is unavailable", () => {
    render(
      <TranscriptPane
        {...baseProps}
        segments={[{
          ...segment("s1", 1, "原始识别文字", 0, 2_000),
          correctionStatus: "pending",
        }]}
        aiIndicator={{
          state: "paused",
          label: "AI 已暂停",
          level: null,
          detail: "LLM Provider 不可用，实时理解已暂停",
        }}
      />,
    );

    expect(screen.getByText("原始识别文字")).toBeVisible();
    expect(screen.queryByText("识别原文")).not.toBeInTheDocument();
    expect(screen.queryByText("等待校对")).not.toBeInTheDocument();
  });

  it("uses durable semantic paragraphs as the single visible transcript projection", () => {
    const segments = [
      segment("s1", 1, "原始第一段", 0, 1_000),
      { ...segment("s2", 2, "先挥百分之五", 1_200, 2_000), correctionStatus: "changed" as const },
    ];
    const paragraphs: SemanticParagraph[] = [{
      meetingId: "meeting-transcript",
      paragraphId: "paragraph-1",
      revision: 2,
      text: "先灰度百分之五，再观察错误率。",
      startMs: 0,
      endMs: 2_000,
      status: "stable",
      checkpointIds: ["s1", "s2"],
      createdAtMs: 1_000,
      updatedAtMs: 2_500,
    }];

    render(<TranscriptPane {...baseProps} segments={segments} semanticParagraphs={paragraphs} />);

    expect(document.querySelectorAll(".transcript-segment")).toHaveLength(1);
    expect(screen.getByText("先灰度百分之五，再观察错误率。")).toBeVisible();
    expect(screen.queryByText("原始第一段")).not.toBeInTheDocument();
    expect(screen.getByText("已校对")).toBeVisible();
  });

  it("does not repeat an active partial already covered by a 45 second durable paragraph", () => {
    const checkpoints = [
      segment("checkpoint-00", 1, "我们先确认本次发布只覆盖核心链路，", 0, 15_000),
      segment("checkpoint-15", 2, "灰度期间持续观察错误率和延迟，", 15_000, 30_000),
      segment("checkpoint-30", 3, "如果指标越线就由值班负责人执行回滚。", 30_000, 45_000),
    ];
    const canonicalText = checkpoints.map((checkpoint) => checkpoint.text).join("");
    const paragraphs: SemanticParagraph[] = [{
      meetingId: "meeting-transcript",
      paragraphId: "paragraph-continuous-45s",
      revision: 3,
      text: canonicalText,
      startMs: 0,
      endMs: 45_000,
      status: "active",
      checkpointIds: checkpoints.map((checkpoint) => checkpoint.segmentId),
      createdAtMs: 15_000,
      updatedAtMs: 45_000,
    }];

    render(
      <TranscriptPane
        {...baseProps}
        segments={checkpoints}
        semanticParagraphs={paragraphs}
        activePartial={{
          segmentId: "checkpoint-30",
          text: canonicalText,
          startedAtMs: 30_000,
          updatedAtMs: 45_000,
        }}
      />,
    );

    expect(document.querySelectorAll(".transcript-segment")).toHaveLength(1);
    expect(screen.getAllByText(canonicalText)).toHaveLength(1);
    expect(document.querySelector(".active-partial")).not.toBeInTheDocument();
  });

  it("keeps automatic speaker labels hidden until the user enables the experimental view", async () => {
    const user = userEvent.setup();
    render(
      <TranscriptPane
        {...baseProps}
        segments={[
          {
            ...segment("s1", 1, "我们先确认发布范围，", 0, 2_000),
            speakerId: "cluster-a",
            speakerLabel: "Speaker 1",
            speakerConfidence: 0.91,
          },
          {
            ...segment("s2", 2, "我来负责回滚预案。", 2_200, 4_000),
            speakerId: "cluster-b",
            speakerLabel: "Speaker 2",
            speakerConfidence: 0.52,
          },
        ]}
        speakers={[
          meetingSpeaker("cluster-a", "Speaker 1"),
          { ...meetingSpeaker("cluster-b", "Speaker 2"), ordinal: 2 },
        ]}
      />,
    );

    expect(document.querySelectorAll(".transcript-segment")).toHaveLength(1);
    expect(screen.queryByText("Speaker 1")).not.toBeInTheDocument();
    expect(screen.queryByText("Speaker 2")).not.toBeInTheDocument();

    await user.click(screen.getByRole("checkbox", { name: "实验说话人" }));
    expect(screen.getByText("Speaker 1")).toBeVisible();
    expect(screen.getByText("Speaker 2")).toBeVisible();
    expect(screen.getByLabelText("自动说话人置信度较低")).toBeVisible();
    expect(screen.queryByText(/张工|李工|真实姓名/)).not.toBeInTheDocument();
  });

  it("updates a semantic paragraph speaker in place without repeating its text", () => {
    const original = {
      ...segment("s1", 1, "确认灰度比例。", 0, 2_000),
      speakerId: "speaker-a",
      speakerLabel: "发言人 1",
      speakerConfidence: 0.82,
      speakerAttributionRevision: 1,
    };
    const paragraphs: SemanticParagraph[] = [{
      meetingId: "meeting-transcript",
      paragraphId: "paragraph-speaker",
      revision: 1,
      text: "确认灰度比例。",
      startMs: 0,
      endMs: 2_000,
      status: "stable",
      checkpointIds: ["s1"],
      speakerId: "speaker-a",
      speakerLabel: "发言人 1",
      speakerConfidence: 0.82,
      createdAtMs: 1_000,
      updatedAtMs: 2_000,
    }];
    const { rerender } = render(
      <TranscriptPane
        {...baseProps}
        segments={[original]}
        semanticParagraphs={paragraphs}
        speakers={[meetingSpeaker("speaker-a", "发言人 1", "user")]}
      />,
    );

    rerender(
      <TranscriptPane
        {...baseProps}
        segments={[{
          ...original,
          speakerId: "speaker-b",
          speakerLabel: "发言人 2",
          speakerConfidence: 0.93,
          speakerAttributionRevision: 2,
        }]}
        semanticParagraphs={paragraphs}
        speakers={[meetingSpeaker("speaker-b", "发言人 2", "user")]}
      />,
    );

    expect(document.querySelectorAll(".transcript-segment")).toHaveLength(1);
    expect(screen.getAllByText("确认灰度比例。")).toHaveLength(1);
    expect(screen.getByText("发言人 2")).toBeVisible();
    expect(screen.queryByText("发言人 1")).not.toBeInTheDocument();
  });

  it("does not invent a speaker for a mixed or unknown semantic paragraph", () => {
    const paragraphs: SemanticParagraph[] = [{
      meetingId: "meeting-transcript",
      paragraphId: "paragraph-mixed",
      revision: 1,
      text: "两位参会者连续发言。",
      startMs: 0,
      endMs: 4_000,
      status: "stable",
      checkpointIds: ["s1", "s2"],
      speakerId: "stale-speaker",
      speakerLabel: "不应显示的旧标签",
      speakerConfidence: 0.9,
      createdAtMs: 1_000,
      updatedAtMs: 4_000,
    }];
    render(
      <TranscriptPane
        {...baseProps}
        segments={[
          {
            ...segment("s1", 1, "第一位发言。", 0, 2_000),
            speakerId: "speaker-a",
            speakerLabel: "发言人 1",
            speakerAttributionRevision: 1,
          },
          {
            ...segment("s2", 2, "第二位发言。", 2_000, 4_000),
            speakerId: "speaker-b",
            speakerLabel: "发言人 2",
            speakerAttributionRevision: 1,
          },
        ]}
        semanticParagraphs={paragraphs}
      />,
    );

    expect(screen.getByText("两位参会者连续发言。")).toBeVisible();
    expect(document.querySelector(".speaker-row")).not.toBeInTheDocument();
    expect(screen.queryByText(/不应显示的旧标签|未知说话人/)).not.toBeInTheDocument();
  });

  it("renames a stable speaker without breaking its transcript timestamp", async () => {
    const user = userEvent.setup();
    const onRenameSpeaker = vi.fn().mockResolvedValue(undefined);
    const onSeekAudio = vi.fn();
    render(
      <TranscriptPane
        {...baseProps}
        segments={[{
          ...segment("s1", 1, "确认灰度比例。", 5_000, 7_000),
          speakerId: "cluster-a",
          speakerLabel: "Speaker 1",
          speakerConfidence: 0.9,
        }]}
        speakers={[meetingSpeaker("cluster-a", "Speaker 1")]}
        onRenameSpeaker={onRenameSpeaker}
        onSeekAudio={onSeekAudio}
      />,
    );

    await user.click(screen.getByRole("checkbox", { name: "实验说话人" }));
    await user.click(screen.getByRole("button", { name: "Speaker 1" }));
    const input = screen.getByRole("textbox", { name: "重命名 Speaker 1" });
    await user.clear(input);
    await user.type(input, "张工");
    await user.click(screen.getByRole("button", { name: "保存 Speaker 1 的名称" }));

    expect(onRenameSpeaker).toHaveBeenCalledWith("cluster-a", "张工");
    await user.click(screen.getByRole("button", { name: "在录音中定位到 00:05" }));
    expect(onSeekAudio).toHaveBeenCalledWith(5_000);
  });

  it("keeps the reader's historical scroll position and offers an explicit return to latest", async () => {
    const user = userEvent.setup();
    const initial = [
      segment("s1", 1, "第一段", 0, 1_000),
      segment("s2", 2, "第二段", 5_000, 6_000),
    ];
    const { rerender } = render(<TranscriptPane {...baseProps} segments={initial} />);
    const scroll = screen.getByTestId("transcript-scroll");
    Object.defineProperties(scroll, {
      scrollHeight: { configurable: true, value: 1_000 },
      clientHeight: { configurable: true, value: 400 },
      scrollTop: { configurable: true, writable: true, value: 100 },
    });
    fireEvent.scroll(scroll);

    rerender(
      <TranscriptPane
        {...baseProps}
        segments={[...initial, segment("s3", 3, "第三段新内容", 10_000, 11_000)]}
      />,
    );

    const notice = await screen.findByTestId("transcript-new-content");
    expect(notice).toHaveTextContent("有 1 段新内容，回到最新");
    expect(scroll.scrollTop).toBe(100);

    await user.click(notice);
    expect(scroll.scrollTop).toBe(1_000);
    expect(within(scroll).queryByTestId("transcript-new-content")).not.toBeInTheDocument();
  });

  it("bounds a simulated one-hour meeting while search still finds an older loaded segment", () => {
    const segments = Array.from({ length: 1_200 }, (_, index) => segment(
      `long-${index + 1}`,
      index + 1,
      index === 20 ? "需要回看较早的容量结论" : `会议记录 ${index + 1}`,
      index * 3_000,
      index * 3_000 + 1_000,
    ));
    const { rerender } = render(<TranscriptPane {...baseProps} segments={segments} mergeSegments={false} />);

    expect(document.querySelectorAll(".transcript-segment")).toHaveLength(500);
    expect(screen.getByText(/较早的 700 段已折叠/)).toBeVisible();
    rerender(<TranscriptPane {...baseProps} segments={segments} mergeSegments={false} evidenceSegmentId="long-21" />);
    expect(screen.getByText("需要回看较早的容量结论")).toBeVisible();
    expect(document.querySelectorAll(".transcript-segment")).toHaveLength(500);

    fireEvent.change(screen.getByRole("textbox", { name: "搜索会议文字" }), {
      target: { value: "容量结论" },
    });
    expect(screen.getByText("需要回看较早的容量结论")).toBeVisible();
    expect(document.querySelectorAll(".transcript-segment")).toHaveLength(1);
  });
});

it("offers keyboard-accessible actions for a whole paragraph and preserves its original evidence", async () => {
  const ask = vi.fn();
  const save = vi.fn();
  render(<TranscriptPane {...baseProps} segments={[segment("s", 1, "如何避免重试风暴？", 1000, 3000)]}
    onAskSelection={ask} onSaveSelection={save} />);
  const controls = within(screen.getByRole("group", { name: "这段会议文字" }));
  const selection = { text: "如何避免重试风暴？", segmentIds: ["s"] };
  const explain = controls.getByRole("button", { name: "解释" });
  explain.focus();
  await userEvent.keyboard("{Enter}");
  expect(ask).toHaveBeenCalledWith(selection, "explain");
  fireEvent.click(controls.getByRole("button", { name: "问 AI" }));
  expect(ask).toHaveBeenCalledWith(selection, "ask");
  fireEvent.click(controls.getByRole("button", { name: "记笔记" }));
  expect(save).toHaveBeenCalledWith(selection);
});

it("does not call disabled correction a failure and follows the live switch", async () => {
  const response = vi.fn().mockResolvedValueOnce(Response.json({ enabled: false }))
    .mockResolvedValueOnce(Response.json({ enabled: true }));
  vi.stubGlobal("fetch", response);
  const row = { ...segment("first", 1, "讨论预算", 0, 900), correctionStatus: "failed_preserved_original" as const };
  const ui = render(<TranscriptPane {...baseProps} segments={[row]} />);
  await waitFor(() => expect(response).toHaveBeenCalledOnce());
  expect(screen.queryByText(/已保留原文|校对未完成/)).not.toBeInTheDocument();
  window.dispatchEvent(new Event("talktrace:correction-changed"));
  expect(await screen.findByText("校对未完成")).toBeVisible();
  ui.rerender(<TranscriptPane {...baseProps} segments={[{ ...row, correctionErrorClass: "correction_disabled_by_setting" }]} />);
  expect(screen.queryByText(/已保留原文|校对未完成/)).not.toBeInTheDocument();
});
