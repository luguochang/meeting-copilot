"""One isolated, offline X-ASR session per imported recording."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event, Timer
from uuid import uuid4

from ..asr.engine_registry import EngineError, SHERPA, engine_spec
from ..runtime_paths import resolve_data_root, sherpa_model_path

PROVIDER = "sherpa_xasr_960_batch"
MISSING_MODEL_MESSAGE = "请先在「离线能力」下载或导入 128 MB 轻量语音模型，再导入录音。"
RATE = 16_000


def availability(data_dir=None, env=None) -> str:
    spec = engine_spec(SHERPA, data_dir)
    if env is not None and env is not os.environ:
        spec = replace(spec, model=sherpa_model_path(data_dir, environ=env),
                       python=Path(env.get("MEETING_COPILOT_SHERPA_PYTHON", spec.python)),
                       worker=Path(env.get("MEETING_COPILOT_SHERPA_WORKER", spec.worker)))
    if spec.missing():
        return "sherpa_model_missing"
    try:
        spec.verify(data_dir or resolve_data_root(environ=env))
    except (EngineError, OSError):
        return "sherpa_model_invalid"
    return "ready"


def _is_canonical(path: Path) -> bool:
    if path.suffix.lower() != ".wav":
        return False
    try:
        with wave.open(str(path), "rb") as wav:
            return (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (RATE, 1, 2)
    except (EOFError, wave.Error):
        return False


def _send(pipe, command, **fields):
    pipe.write(json.dumps({"command": command, **fields}).encode("ascii") + b"\n")
    pipe.flush()


def _feed(pipe, sid, path):
    ends = [0]
    _send(pipe, "start_session", session_id=sid, sample_rate=RATE, channels=1, audio_encoding="pcm_s16le")
    with wave.open(str(path), "rb") as wav:
        total = wav.getnframes()
        if not total:
            raise ValueError("录音没有可用的音频帧。")
        while pcm := wav.readframes(RATE // 2):
            _send(pipe, "audio", session_id=sid, pcm_base64=base64.b64encode(pcm).decode("ascii"))
            position = wav.tell()
            if position == total:
                break
            # Bound stream history on long imports, preferring a quiet gap.
            span = position - ends[-1]
            if span >= 45 * RATE or (span >= 20 * RATE and max(map(abs, memoryview(pcm).cast("h"))) < 400):
                _send(pipe, "flush_utterance", session_id=sid, boundary_id=str(len(ends)))
                ends.append(position)
        if wav.tell() != total:
            raise ValueError("录音帧不完整，请检查原文件。")
    _send(pipe, "end_session", session_id=sid, boundary_id=str(len(ends)))
    _send(pipe, "shutdown")
    ends.append(total)
    return ends


def _read(pipe, sid):
    ready = json.loads(pipe.readline())
    if (ready.get("event_type") != "ready" or ready.get("provider") != SHERPA
            or ready.get("is_mock") is not False or ready.get("provider_mode") != "real"
            or ready.get("torch_loaded") or ready.get("funasr_loaded")):
        raise RuntimeError("轻量转写进程启动失败。")
    texts = []
    terminal = ""
    samples = None
    for line in pipe:
        event = json.loads(line)
        kind = event.get("event_type")
        if event.get("session_id") != sid or kind == "error":
            raise RuntimeError("轻量转写进程返回异常。")
        seq = len(texts) + 1
        if event.get("partial_semantics") == "terminal_snapshot":
            if event.get("segment_seq") != seq:
                raise RuntimeError("轻量转写分段顺序异常。")
            terminal = event["text"].strip()
        if kind == "utterance_boundary_complete":
            if event.get("segment_seq") != seq or event.get("boundary_id") != str(seq):
                raise RuntimeError("轻量转写分段回执不匹配。")
            texts.append(terminal)
            terminal = ""
        if kind == "telemetry":
            samples = event.get("input_samples")
        if kind == "session_ended" and event.get("status") == "completed":
            return texts, samples
    raise RuntimeError("轻量转写进程提前结束。")


def _windows_job(child):
    """Bind just this suspended Python launcher and descendants to the import lifetime."""
    import ctypes as ct
    from ctypes import wintypes as wt

    class BasicLimits(ct.Structure):
        _fields_ = [("time", ct.c_int64 * 2), ("flags", wt.DWORD), ("working_set", ct.c_size_t * 2),
                    ("active", wt.DWORD), ("affinity", ct.c_size_t), ("priority", wt.DWORD * 2)]

    class Limits(ct.Structure):
        _fields_ = [("basic", BasicLimits), ("io", ct.c_uint64 * 6), ("memory", ct.c_size_t * 4)]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (wt.LPVOID, wt.LPCWSTR)
    kernel.CreateJobObjectW.restype = wt.HANDLE
    kernel.SetInformationJobObject.argtypes = (wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (wt.HANDLE, wt.HANDLE)
    kernel.TerminateJobObject.argtypes = (wt.HANDLE, wt.UINT)
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    try:
        limits = Limits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(handle, 9, ct.byref(limits), ct.sizeof(limits)):
            raise ct.WinError(ct.get_last_error())
        process = wt.HANDLE(child._handle)
        if not kernel.AssignProcessToJobObject(handle, process):
            raise ct.WinError(ct.get_last_error())
        # Popen closes the primary thread handle; resume via the owned process handle.
        resume = ct.WinDLL("ntdll").NtResumeProcess
        resume.argtypes = (wt.HANDLE,)
        if resume(process) != 0:
            raise OSError("轻量转写进程未能启动。")
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    return kernel, handle


@contextmanager
def _owned_child(command, env):
    flags = subprocess.CREATE_NO_WINDOW | 0x4 if os.name == "nt" else 0  # CREATE_SUSPENDED
    with subprocess.Popen(
        command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, creationflags=flags,
    ) as child:
        job = None
        try:
            if os.name == "nt":
                job = _windows_job(child)

            def terminate():
                if job is not None:
                    job[0].TerminateJobObject(job[1], 1)
                elif child.poll() is None:
                    child.kill()

            yield child, terminate
        finally:
            if job is not None:
                job[0].CloseHandle(job[1])
            elif child.poll() is None:
                child.kill()


def _exchange(child, path, sid, terminate):
    # Keep the read pipe draining while the writer enforces finite pipe backpressure.
    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(_feed, child.stdin, sid, path)
        writer.add_done_callback(lambda future: terminate() if future.exception() else None)
        try:
            texts, samples = _read(child.stdout, sid)
            ends = writer.result()
            if child.wait() or samples != ends[-1] or len(texts) != len(ends) - 1:
                raise RuntimeError("轻量转写未完整处理录音。")
            return texts, ends
        finally:
            if child.poll() is None:
                terminate()


def _run(spec, path, timeout):
    command, env = spec.command()
    expired = Event()

    def stop():
        if child.poll() is None:
            expired.set()
            terminate()

    with _owned_child([*command, "--resident"], env) as (child, terminate):
        watchdog = Timer(timeout, stop)
        watchdog.start()
        try:
            return _exchange(child, path, uuid4().hex, terminate)
        except Exception as exc:
            if expired.is_set():
                raise subprocess.TimeoutExpired("sherpa_xasr_960_batch", timeout) from None
            raise RuntimeError("轻量转写未完成，请检查录音与模型后重试。") from exc
        finally:
            watchdog.cancel()
            watchdog.join()


def _report(texts, ends, model_version):
    segments = [
        {"text": text, "start_ms": round(ends[i] * 1000 / RATE),
         "end_ms": round(ends[i + 1] * 1000 / RATE), "provider": PROVIDER}
        for i, text in enumerate(texts) if text
    ]
    return {
        "text": "".join(texts),
        "provider": PROVIDER,
        "segments": segments,
        "audio_duration_seconds": ends[-1] / RATE,
        "raw": {"provider": PROVIDER, "mode": "local_file", "model_id": model_version,
                "provider_mode": "real", "is_mock": False},
        "batch": {"batch_mode": "local_file", "safe_to_download_models": False,
                  "safe_to_call_remote_asr": False, "safe_to_call_llm": False},
    }


def transcribe(audio_path, timeout, *, normalize, preserve_preprocessed, data_dir):
    spec = engine_spec(SHERPA, data_dir)
    spec.verify(data_dir or resolve_data_root())
    wav = audio_path
    keep = False
    try:
        if not _is_canonical(audio_path):
            wav = normalize(audio_path)
        if not _is_canonical(wav):
            raise ValueError("需要 FFmpeg 将录音转换为 16 kHz 单声道 PCM16 WAV。")
        texts, ends = _run(spec, wav, timeout)
        report = _report(texts, ends, spec.model_version)
        if preserve_preprocessed:
            report["normalized_audio_path"] = str(wav)
            keep = True
        return report
    finally:
        if wav != audio_path and not keep:
            wav.unlink(missing_ok=True)
