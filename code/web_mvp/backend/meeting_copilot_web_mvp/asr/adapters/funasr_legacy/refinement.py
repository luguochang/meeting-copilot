from __future__ import annotations

import math
import struct
import time
import wave
from pathlib import Path

from meeting_copilot_web_mvp import asr_resource_guard as resource_guard

from .offline_config import (
    _FILE_CHUNK_ENERGY_WINDOW_SAMPLES,
    _FILE_CHUNK_MAX_SAMPLES,
    _FILE_CHUNK_MIN_SAMPLES,
    _FILE_CHUNK_SEARCH_STEP_SAMPLES,
    RefinementResult,
    realtime_refiner_policy,
    refinement_capability,
)
from .pool import _get_resident_refiner


def _pcm_f32_to_pcm16(payload: bytes) -> bytes:
    if not payload or len(payload) % 4:
        raise ValueError("pcm_unaligned")
    pcm16 = bytearray(len(payload) // 2)
    for index, (sample,) in enumerate(struct.iter_unpack("<f", payload)):
        if not math.isfinite(sample):
            raise ValueError("pcm_non_finite")
        clamped = max(-1.0, min(1.0, sample))
        value = round(clamped * (32_767 if clamped >= 0 else 32_768))
        struct.pack_into("<h", pcm16, index * 2, value)
    return bytes(pcm16)


def refine_pcm_f32(payload: bytes, *, timeout_s: float = 30.0) -> RefinementResult:
    """Refine one 16 kHz mono float32 segment using local offline FunASR."""
    try:
        pcm16 = _pcm_f32_to_pcm16(payload)
    except ValueError as exc:
        return RefinementResult(text="", status="invalid_audio", reason=str(exc))
    policy = realtime_refiner_policy()
    if not policy["realtime_refinement_enabled"]:
        return RefinementResult(
            text="",
            status="bypassed",
            reason=str(policy["degradation_reason"]),
        )
    capability = refinement_capability()
    if capability["status"] != "ready":
        return RefinementResult(
            text="",
            status="unavailable",
            model_id=capability.get("model_id"),
            reason="offline_refinement_components_missing",
        )
    try:
        resident = _get_resident_refiner()
        if policy["mode"] == "prewarm":
            return resident.refine(pcm16, timeout_s=timeout_s, allow_cold_start=False)
        return resident.refine_on_demand(pcm16, timeout_s=timeout_s)
    except resource_guard.AsrResourceError as error:
        return RefinementResult(text="", status="failed", reason=error.code)


def _split_pcm16_for_file_refinement(pcm16: bytes) -> list[bytes]:
    samples = memoryview(pcm16).cast("h")
    total_samples = len(samples)
    if total_samples <= _FILE_CHUNK_MAX_SAMPLES:
        return [pcm16]

    chunks: list[bytes] = []
    chunk_start = 0
    while total_samples - chunk_start > _FILE_CHUNK_MAX_SAMPLES:
        search_start = chunk_start + _FILE_CHUNK_MIN_SAMPLES
        search_end = chunk_start + _FILE_CHUNK_MAX_SAMPLES
        best_cut = search_end
        best_energy: int | None = None
        half_window = _FILE_CHUNK_ENERGY_WINDOW_SAMPLES // 2
        for candidate in range(
            search_start,
            search_end + 1,
            _FILE_CHUNK_SEARCH_STEP_SAMPLES,
        ):
            window_start = max(chunk_start, candidate - half_window)
            window_end = min(total_samples, candidate + half_window)
            energy = sum(abs(sample) for sample in samples[window_start:window_end])
            if best_energy is None or energy < best_energy:
                best_energy = energy
                best_cut = candidate
        chunks.append(samples[chunk_start:best_cut].tobytes())
        chunk_start = best_cut
    if chunk_start < total_samples:
        chunks.append(samples[chunk_start:].tobytes())
    return chunks


def _join_refined_file_chunks(parts: list[str]) -> str:
    joined = ""
    for raw_part in parts:
        part = raw_part.strip()
        if not part:
            continue
        if (
            joined
            and joined[-1].isascii()
            and joined[-1].isalnum()
            and part[0].isascii()
            and part[0].isalnum()
        ):
            joined += " "
        joined += part
    return joined


def _pcm16_is_exact_silence(pcm16: bytes) -> bool:
    """Identify a chunk that contains no PCM signal at all.

    File refinement may split a recording at a long trailing silence. An empty
    FunASR result for that final all-zero chunk is a valid no-op, while an
    empty result for non-silent audio must remain fail-closed.
    """

    if not pcm16 or len(pcm16) % 2:
        return False
    return not any(memoryview(pcm16).cast("h"))


def _refine_file_chunks(pcm16, timeout_s, retry_failed, resident):
    chunks = _split_pcm16_for_file_refinement(pcm16)
    deadline = time.monotonic() + timeout_s
    texts: list[str] = []
    model_id: str | None = None
    for index, chunk in enumerate(chunks, start=1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return RefinementResult(
                text="",
                status="failed",
                model_id=model_id,
                reason=f"offline_chunk_{index}_timeout",
            )
        kwargs = {"retry_failed": True} if retry_failed and index == 1 else {}
        result = resident.refine(chunk, timeout_s=remaining, **kwargs)
        model_id = result.model_id or model_id
        if not result.authoritative:
            if (
                index == len(chunks)
                and result.reason == "offline_text_empty"
                and _pcm16_is_exact_silence(chunk)
            ):
                continue
            return RefinementResult(
                text="",
                status=result.status,
                model_id=model_id,
                reason=result.reason if result.reason in resource_guard.RESOURCE_ERROR_CODES else f"offline_chunk_{index}:{result.reason or result.status}",
            )
        texts.append(result.text)
    text = _join_refined_file_chunks(texts)
    if not text:
        return RefinementResult(
            text="",
            status="empty",
            model_id=model_id,
            reason="offline_text_empty",
        )
    return RefinementResult(text=text, status="refined", model_id=model_id)

def refine_wav_file(audio_path: Path, *, timeout_s: float = 180.0, retry_failed: bool = False) -> RefinementResult:
    """Transcribe one normalized 16 kHz mono PCM WAV with the resident model."""
    try:
        with wave.open(str(audio_path), "rb") as wav_file:
            if (
                wav_file.getnchannels(),
                wav_file.getsampwidth(),
                wav_file.getframerate(),
                wav_file.getcomptype(),
            ) != (1, 2, 16_000, "NONE"):
                return RefinementResult(
                    text="",
                    status="invalid_audio",
                    reason="wav_must_be_pcm16_mono_16khz",
                )
            # Admission precedes the full-file PCM buffer and chunk copies.
            resource_guard.check_capacity(
                resource_guard.WARM_INFERENCE_PROFILE,
                wav_file.getnframes() * wav_file.getnchannels() * wav_file.getsampwidth(),
            )
            pcm16 = wav_file.readframes(wav_file.getnframes())
    except resource_guard.AsrResourceError as error:
        return RefinementResult(text="", status="failed", reason=error.code)
    except (OSError, EOFError, wave.Error) as exc:
        return RefinementResult(text="", status="invalid_audio", reason=type(exc).__name__)
    capability = refinement_capability()
    if capability["status"] != "ready":
        return RefinementResult(
            text="",
            status="unavailable",
            model_id=capability.get("model_id"),
            reason="offline_refinement_components_missing",
        )
    try:
        resident = _get_resident_refiner()
    except resource_guard.AsrResourceError as error:
        return RefinementResult(text="", status="failed", reason=error.code)
    return _refine_file_chunks(pcm16, timeout_s, retry_failed, resident)
