/** A receipt applies to a single socket, not to the entire meeting. */
type ReceiptEvent = Record<string, unknown>;
export type RecordingGap = { startMs: number; endMs: number | null };

const samplesPerMs = 16;
const maxQueuedFrames = 450;
const maxGaps = 128;
const maxBufferedBytes = 2 * 1024 * 1024;

function clock(ms: number): string {
  const pad = (x: number) => String(x).padStart(2, "0");
  const total = Math.floor(ms);
  const fraction = total % 1000;
  return `${pad(Math.floor(total / 60000))}:${pad(Math.floor(total / 1000) % 60)}`
    + (fraction ? `.${String(fraction).padStart(3, "0")}` : "");
}

export function formatRecordingWarning(confirmedMs: number | null, gaps: RecordingGap[], reason = "录音可能不完整"): string {
  const confirmed = confirmedMs === null ? "尚无回执" : clock(confirmedMs);
  const ranges = gaps.slice(0, 3).map(({ startMs, endMs }) =>
    `${clock(startMs)}–${endMs === null ? "结束时间待核对" : clock(endMs)}`);
  const remaining = gaps.length > ranges.length ? `等 ${gaps.length} 处` : "";
  return `${reason}。已确认保存时长：${confirmed}。可能缺失区间：${ranges.join("、") || "待核对"}${remaining}。请在会后回放核对，必要时补录。`;
}

function count(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : null;
}

export class RecordingReceipt {
  private frames: Float32Array[] = [];
  private gaps: RecordingGap[] = [];
  private epochStart = 0;
  private epochSkipped = 0;
  private overflow: Array<{ start_ms: number; end_ms: number | null; reason: string }> = [];
  private sent = 0;
  private confirmed = 0;
  private previousConfirmed = 0;
  private acknowledged = false;
  private supportsEndSamples = false;
  private problem = "";
  private closed = false;
  private endRequested = false;
  private complete = false;
  private dropped = 0;
  private captured = 0;

  get confirmedDurationMs() {
    return this.acknowledged ? this.previousConfirmed + this.confirmed : null;
  }

  get droppedFrames() { return this.dropped; }

  get warning() {
    if (!this.problem && !this.gaps.length) return null;
    return formatRecordingWarning(this.confirmedDurationMs, this.gaps, this.problem || "录音可能不完整");
  }

  private markGap(startMs: number, endMs: number | null) {
    const last = this.gaps.at(-1);
    if (last && last.endMs === startMs) last.endMs = endMs;
    else if (last && this.gaps.length >= maxGaps) last.endMs = null;
    else this.gaps.push({ startMs, endMs });
  }

  private markOverflow(skipped: number) {
    // The server counts only transmitted samples. Report missing capture time
    // separately, relative to the socket that will drain the remaining queue.
    const start = this.sent + this.epochSkipped;
    const startMs = Math.round(start / samplesPerMs);
    const endMs = Math.round((start + skipped) / samplesPerMs);
    const last = this.overflow.at(-1);
    if (last && last.end_ms === startMs) last.end_ms = endMs;
    else if (last && this.overflow.length >= maxGaps) last.end_ms = null;
    else this.overflow.push({ start_ms: startMs, end_ms: endMs, reason: "browser_queue_overflow" });
    const offset = this.epochStart / samplesPerMs;
    this.markGap(offset + startMs, offset + endMs);
    this.epochSkipped += skipped;
    this.dropped += 1;
    this.problem = "部分音频未能发送";
  }

  enqueue(frame: Float32Array) {
    this.captured += frame.length;
    if (this.frames.length >= maxQueuedFrames) {
      this.markOverflow(this.frames.shift()!.length);
    }
    this.frames.push(frame);
  }

  flush(socket: WebSocket, force: boolean) {
    while (this.frames.length && (force || socket.bufferedAmount < maxBufferedBytes)) {
      if (socket.readyState !== WebSocket.OPEN) return;
      const frame = this.frames[0];
      // A throwing send must leave the frame in front of the unsent queue.
      socket.send(frame.slice().buffer);
      this.sent += frame.length;
      this.frames.shift();
    }
  }

  beginConnection() {
    this.closed = false;
    this.supportsEndSamples = false;
  }

  disconnected(reason: string) {
    if (this.closed) return;
    this.closed = true;
    this.problem = reason;
    const savedEnd = this.epochStart / samplesPerMs + this.confirmed;
    if (this.sent > 0) {
      this.epochStart += this.sent + this.epochSkipped;
      if (this.sent / samplesPerMs > this.confirmed) this.markGap(savedEnd, this.epochStart / samplesPerMs);
      this.overflow = [];
      this.epochSkipped = 0;
    }
    this.previousConfirmed += this.confirmed;
    this.sent = 0;
    this.confirmed = 0;
  }

  requestEnd(socket: WebSocket) {
    this.endRequested = true;
    socket.send(this.supportsEndSamples ? JSON.stringify({
      command: "END",
      sent_samples: this.sent,
      client_gaps: this.overflow.length ? this.overflow : undefined,
    }) : "END");
  }

  observe(event: ReceiptEvent) {
    if (this.closed) return;
    if (event.supports_end_samples === true) this.supportsEndSamples = true;
    const terminal = event.event_type === "end_of_stream";
    if (!terminal && event.event_type !== "recording_progress") return;
    const persisted = count(event.persisted_samples);
    const received = count(event.received_samples);
    const duration = count(event.confirmed_duration_ms) ?? (persisted === null ? null : persisted / samplesPerMs);
    if (duration !== null) {
      this.acknowledged = true;
      this.confirmed = Math.min(duration, (persisted ?? this.sent) / samplesPerMs, this.sent / samplesPerMs);
    }
    const gaps = Array.isArray(event.gaps) ? event.gaps : [];
    for (const gap of gaps) {
      const start = count(gap?.start_ms);
      const end = count(gap?.end_ms);
      if (gap?.reason === "browser_queue_overflow" &&
          this.overflow.some((local) => local.start_ms === start && local.end_ms === end)) continue;
      if (start !== null) this.markGap(this.epochStart / samplesPerMs + start,
        end !== null && end >= start ? this.epochStart / samplesPerMs + end : null);
    }
    if (gaps.length || ["partial", "partial_failure", "incomplete"].includes(String(event.audio_status))) {
      this.problem = "服务端报告录音不完整";
    }
    if (terminal) {
      this.complete = this.endRequested && event.audio_status === "saved" && event.recording_saved === true
        && persisted === this.sent && received === this.sent && this.sent > 0 && !this.frames.length
        && duration !== null && Math.abs(duration - this.sent / samplesPerMs) < 1
        && !this.problem && !this.gaps.length;
      if (!this.complete) this.problem ||= "未能确认录音完整";
    }
  }

  finish(error?: string) {
    if (this.complete && !error) return null;
    this.problem ||= error || "未收到录音保存回执";
    if (!this.gaps.length || this.frames.length > 0) {
      const start = this.epochStart / samplesPerMs + this.confirmed;
      const end = this.captured / samplesPerMs;
      if (start < end) this.markGap(start, end);
    }
    return this.warning;
  }
}
