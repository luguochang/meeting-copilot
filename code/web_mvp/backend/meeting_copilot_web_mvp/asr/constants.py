"""Streaming thresholds and protocol budgets shared across sessions."""

from __future__ import annotations

from meeting_copilot_web_mvp.funasr_resident import FUNASR_BOUNDARY_ACK_TIMEOUT_S
from meeting_copilot_web_mvp.logging_config import get_logger

_log = get_logger("meeting_copilot_web_mvp.asr_stream")
# Real Windows microphone captures keep a low room-noise floor around -45 dB.
# A -50.5 dB threshold misses natural one-second pauses and defers every final
# to the 15-second hard boundary. -44.4 dB preserves quiet speech while
# allowing those measured pauses to close the current ASR checkpoint.
VAD_SILENCE_RMS_THRESHOLD = 0.006
VAD_ENDPOINT_SILENCE_MS = 900
# Keep a short amount of room tone before the first voiced frame for endpoint
# refinement, but never let a long pre-speech pause grow the ASR buffer.
VAD_PREROLL_MS = 300
# A disconnected socket must contain more than one short energy spike before
# offline refinement is allowed to invent an authoritative recovery segment.
# Browser capture commonly delivers 100 ms frames; 300 ms preserves genuine
# short utterances while rejecting the measured transient-noise failure.
VAD_INTERRUPTED_BACKFILL_MIN_VOICED_MS = 300
# Long uninterrupted speech must still produce bounded confirmed segments so
# downstream correction and suggestion work can run while the meeting is live.
VAD_MAX_SEGMENT_MS = 15_000
# Once the soft limit is reached, prefer the first low-energy frame instead of
# slicing continuous speech at an arbitrary PCM boundary. The grace remains
# bounded so downstream realtime work cannot be deferred indefinitely.
VAD_MAX_SEGMENT_GRACE_MS = 900
# Generic snapshot partials need a stronger admission floor. Explicit FunASR
# incremental chunks are accumulated separately and use the authoritative-final
# guard when an endpoint is reached.
VAD_MIN_FINAL_TEXT_CHARS = 6
STREAM_FLUSH_COMMAND = "FLUSH"
ASR_CONFIDENCE_SOURCE_REALTIME_REPORTED = "realtime_provider_reported_score"
ASR_CONFIDENCE_SOURCE_REALTIME_UNAVAILABLE = "realtime_provider_no_score"
ASR_CONFIDENCE_SOURCE_REALTIME_INVALID = "realtime_provider_invalid_score"
ASR_CONFIDENCE_SOURCE_OFFLINE_UNAVAILABLE = "offline_refiner_no_score"
ASR_CONFIDENCE_SOURCE_LEGACY_UNATTRIBUTED = "legacy_unattributed_score"
# FunASR's resident protocol labels each streaming result as an
# ``incremental_chunk``.  Keep the accumulator bounded even if a provider
# violates the expected VAD segment duration or starts emitting unusually
# large chunks.  This is deliberately separate from the live projection cap:
# it is the raw hypothesis used for endpoint finalization.
INCREMENTAL_ENDPOINT_TEXT_MAX_CHARS = 1_024
STABLE_PARTIAL_CANDIDATE_MIN_CHARS = 24
STABLE_PARTIAL_CANDIDATE_MIN_CONFIDENCE = 0.80
LIVE_PROJECTION_MAX_FINALS = 512
LIVE_PROJECTION_MAX_PARTIALS = 32
LIVE_PROJECTION_MAX_EXTERNAL_REVISIONS = 128
SIDECAR_READER_DRAIN_TIMEOUT_S = 2.0
SIDECAR_WRITER_DRAIN_TIMEOUT_S = 2.0
SIDECAR_THREAD_JOIN_TIMEOUT_S = 1.0
SIDECAR_PROCESS_WAIT_TIMEOUT_S = 5.0
SIDECAR_WRITE_QUEUE_MAX_CHUNKS = 64
ASR_READY_TIMEOUT_S = 60.0
ASR_READY_BUFFER_MAX_CHUNKS = 240
SIDECAR_GRACEFUL_DRAIN_MARGIN_S = 5.0
SIDECAR_GRACEFUL_DRAIN_MAX_S = 30.0
SIDECAR_GRACEFUL_DRAIN_AUDIO_FACTOR = 2.0
MAX_SESSION_HOTWORD_REGISTRATIONS = 128
# A boundary wait is split into an initial bounded slice and at most one retry.
# The resident session keeps the same in-flight command across slices, so this
# budget limits endpoint latency without issuing duplicate flush commands.
FUNASR_BOUNDARY_MAX_WAIT_S = FUNASR_BOUNDARY_ACK_TIMEOUT_S * 2
FUNASR_BOUNDARY_MAX_WAIT_ATTEMPTS = 2
FUNASR_BOUNDARY_MIN_WAIT_S = 0.001
# After the normal budget, allow one read-only wait for the already queued
# ACK. No PCM is consumed during this wait; failure closes the stream.
FUNASR_BOUNDARY_RECOVERY_WAIT_S = 2.5

STABLE_PARTIAL_CANDIDATE_MARKERS = (
    "灰度",
    "发布",
    "回滚",
    "P99",
    "错误率",
    "延迟",
    "超过",
    "负责",
    "补充",
    "确认",
    "SLO",
    "feature flag",
    "rollback",
    "checklist",
    "风险",
)
