"""Real, local Windows ASR gate. Run with code/web_mvp/backend/.venv/Scripts/python.exe."""
import argparse
import array
import asyncio
from collections import Counter
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import wave
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts/tmp/asr_lightweight_bakeoff/gate"
WAV = ROOT / "tmp/web-rectification-acceptance/meeting-fixture.wav"
BACKEND = ROOT / "code/web_mvp/backend"
MODELS = ROOT / "data/local_runtime/web-models"
STANDARD_PCM_SHA256 = "81a3ff03e1fbfa7bbda66c166ef6a7b1105a4518d418bfd5bc5e06cafae24c19"
PROTOCOL_PCM_SHA256 = "95550b4ba13afa5047dcda10d756f8714d93996d402127241fd640667b3ca77d"
PLACEHOLDER = re.compile(
    r"final transcript for |partial \d+ \(\d+ bytes\)|\b(?:fake|mock) transcript\b|"
    r"^\s*(?:placeholder|模拟转写|占位文本|待转写)[。.\s]*$", re.IGNORECASE)
FACTS = {
    "opening": r"发布验收会议",
    "rollout": r"周[三3].{0,6}(?:百分之五|5[%％]).{0,12}(?:开放|灰度|版本)",
    "owner_one_deadline": r"张明负责.{0,5}周[二2]下午[三3]点前检查",
    "owner_two_deadline": r"李华负责.{0,5}周[三3]上午(?:十|10)点前通知",
    "stop_condition": r"持续录音失败.{0,8}(?:立即|马上)停止",
    "closing": r"下(?:一)?次确认会议.{0,5}周[三3]下午[两二2]点",
}
sys.path.insert(0, str(ROOT / "code/asr_runtime/scripts"))
import asr_gate_observer as observer  # noqa: E402  (independent runtime scripts)

NOW = time.monotonic
sys.dont_write_bytecode = True


def load_wav(path):
    if not path.is_file():
        raise ValueError(f"找不到指定中文会议 WAV：{path}，请使用 --wav 指定样本。")
    with wave.open(str(path), "rb") as stream:
        if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth(),
                stream.getcomptype()) != (16000, 1, 2, "NONE"):
            raise ValueError("样本须为 16 kHz 单声道 PCM16 WAV。")
        count = stream.getnframes()
        data = stream.readframes(count)
    if not count or len(data) != count * 2:
        raise ValueError("音频为空或不完整。")
    samples = array.array("h", data)
    frames = array.array("f", (x / 32768 for x in samples)).tobytes()
    digest = hashlib.sha256(data).hexdigest()
    return frames, {"source_s": count / 16000, "source_frames": count, "pcm_sha256": digest,
                    "standard_fixture": digest in (STANDARD_PCM_SHA256, PROTOCOL_PCM_SHA256)}


def prepare_input(selected, directory, report):
    raw = (selected or WAV).resolve()
    frames, source = load_wav(raw)
    report.update(raw_source_path=str(raw), raw_source_sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
                  raw_source_s=source["source_s"], tail_s=0, input_protocol="explicit_unmodified_wav")
    actual = raw
    if selected is None:
        if source["pcm_sha256"] != STANDARD_PCM_SHA256:
            raise ValueError("默认标准样本的 PCM 与原始验收样本不符。")
        actual = directory / "standard-input.wav"
        with wave.open(str(raw), "rb") as reader, wave.open(str(actual), "wb") as writer:
            writer.setparams(reader.getparams())
            writer.writeframes(reader.readframes(reader.getnframes()))
            writer.writeframes(bytes(16000 * 2 * 2))
        frames, source = load_wav(actual)
        if source["pcm_sha256"] != PROTOCOL_PCM_SHA256:
            raise ValueError("已落盘标准输入未通过 PCM 校验。")
        report.update(tail_s=2, input_protocol="standard_fixture_plus_2s_physical_wav")
    report.update(source_path=str(actual), source_sha256=hashlib.sha256(actual.read_bytes()).hexdigest(), **source)
    return frames, source


class BasicLimits(ct.Structure):
    _fields_ = [("process_time", ct.c_int64), ("job_time", ct.c_int64), ("flags", wt.DWORD),
                ("min_ws", ct.c_size_t), ("max_ws", ct.c_size_t), ("process_count", wt.DWORD),
                ("affinity", ct.c_size_t), ("priority", wt.DWORD), ("scheduling", wt.DWORD)]


class ExtendedLimits(ct.Structure):
    _fields_ = [("basic", BasicLimits), ("io", ct.c_uint64 * 6), ("memory", ct.c_size_t * 4)]


def kernel(name, result, *args):
    api = getattr(ct.WinDLL("kernel32", use_last_error=True), name)
    api.restype, api.argtypes = result, args
    return api


def checked(ok):
    if not ok:
        raise ct.WinError(ct.get_last_error())
    return ok


class OwnedJob:
    """Start suspended so the venv launcher and every descendant enter the same job."""
    def __init__(self):
        import _winapi
        self.handle = checked(kernel("CreateJobObjectW", wt.HANDLE, wt.LPVOID, wt.LPCWSTR)(None, None))
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        try:
            setter = kernel("SetInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD)
            checked(setter(self.handle, 9, ct.byref(limits), ct.sizeof(limits)))
        except BaseException:
            _winapi.CloseHandle(self.handle)
            raise

    def launch(self, command, env, directory):
        import _winapi
        import msvcrt
        with (directory / "service.log").open("wb") as log, open(os.devnull, "rb") as null:
            stdout, stdin = (msvcrt.get_osfhandle(f.fileno()) for f in (log, null))
            si = subprocess.STARTUPINFO()
            si.dwFlags = subprocess.STARTF_USESTDHANDLES
            si.hStdOutput, si.hStdError, si.hStdInput = stdout, stdout, stdin
            si.lpAttributeList = {"handle_list": [stdout, stdin]}
            for handle in (stdout, stdin):
                os.set_handle_inheritable(handle, True)
            process, thread, pid, _ = _winapi.CreateProcess(
                command[0], subprocess.list2cmdline(command), None, None, True,
                0x4 | subprocess.CREATE_NO_WINDOW, env, str(directory), si)
        try:
            assign = kernel("AssignProcessToJobObject", wt.BOOL, wt.HANDLE, wt.HANDLE)
            checked(assign(self.handle, process))
            resume = kernel("ResumeThread", wt.DWORD, wt.HANDLE)
            if resume(thread) == 0xffffffff:
                raise ct.WinError(ct.get_last_error())
            return pid
        except BaseException:
            _winapi.TerminateProcess(process, 1)
            raise
        finally:
            _winapi.CloseHandle(thread)
            _winapi.CloseHandle(process)

    def pids(self):
        class IdList(ct.Structure):
            _fields_ = [("assigned", wt.DWORD), ("count", wt.DWORD), ("pids", ct.c_size_t * 256)]
        data = IdList()
        query = kernel("QueryInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID,
                       wt.DWORD, wt.LPVOID)
        checked(query(self.handle, 3, ct.byref(data), ct.sizeof(data), None))
        return list(data.pids[:data.count])

    def close(self, evidence):
        import _winapi
        try:
            evidence["owned_pids_before_cleanup"] = self.pids()
            terminate = kernel("TerminateJobObject", wt.BOOL, wt.HANDLE, wt.UINT)
            checked(terminate(self.handle, 0))
            deadline = NOW() + 10
            while self.pids() and NOW() < deadline:
                time.sleep(.1)
            evidence["owned_pids_after_cleanup"] = self.pids()
            if evidence["owned_pids_after_cleanup"]:
                raise RuntimeError("隔离服务仍有子进程。")
        finally:
            _winapi.CloseHandle(self.handle)


def clean_env(directory):
    keys = ("SystemRoot", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "SystemDrive",
            "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "ProgramFiles", "ProgramFiles(x86)")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    for key in ("TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOME", "XDG_CACHE_HOME",
                "HF_HOME", "TORCH_HOME", "MODELSCOPE_CACHE", "MPLCONFIGDIR"):
        dest = directory / "cache" / key.lower()
        dest.mkdir(parents=True)
        env[key] = str(dest)
    # Applied before imports in the server and Python workers. No remote ASR, LLM or Pi traffic.
    guard = directory / "sitecustomize.py"
    guard.write_text("import sys\n"
                     "def guard(e, a):\n"
                     "    if e in ('socket.connect','socket.getaddrinfo','socket.sendto'):\n"
                     "        addr = a[:2] if e == 'socket.getaddrinfo' else a[-1]\n"
                     "        host, port = addr[:2] if isinstance(addr, tuple) else ('', 0)\n"
                     "        if host not in ('127.0.0.1', '::1', 'localhost', b'localhost') or port == 8768:\n"
                     "            raise PermissionError('ASR gate: outgoing network disabled')\n"
                     "sys.addaudithook(guard)\n", encoding="utf-8")
    env.update(MEETING_COPILOT_ASR_IDLE_SECONDS="2", PYTHONPATH=str(directory), PYTHONUTF8="1", PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", PYTHON_DOTENV_DISABLED="1", HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", MODELSCOPE_OFFLINE="1", DO_NOT_TRACK="1")
    return env


def serve(directory, port):
    if directory.parent != OUT or not 1024 <= port <= 65535 or port == 8768:
        raise ValueError("隔离服务目录或端口无效。")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            (directory / "error").write_text("端口不可独占绑定，未连接现有服务。", encoding="utf8")
            return 2
        listener.listen()
        sys.path[:0] = [str(ROOT / "tools"), str(BACKEND), str(ROOT / "code/core")]
        from web_quality import quality_environment
        os.environ.update(quality_environment(MODELS, directory / "data", "full"))
        os.environ.update(MEETING_COPILOT_ASR_ENGINE=(directory / "engine").read_text(), MEETING_COPILOT_REALTIME_COACH_ENABLED="0", MEETING_COPILOT_PI_BRIDGE_PREWARM="0",
                          MEETING_COPILOT_REALTIME_COACH_RUNTIME="direct", MEETING_COPILOT_REALTIME_REFINER_POLICY="on_demand")
        from meeting_copilot_web_mvp import llm_service, metrics
        llm_service.REPO_ENV_FILE = metrics.REPO_ENV_FILE = directory / "absent.env"
        from meeting_copilot_web_mvp.app import app
        import uvicorn
        def ready():
            evidence = {"server_pid": os.getpid(), "prewarmed": app.state.funasr_resident_prewarm_ready}
            (directory / "startup.tmp").write_text(json.dumps(evidence))
            (directory / "startup.tmp").replace(directory / "startup.json")
        app.router.add_event_handler("startup", ready)
        uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning",
                                      ws="websockets-sansio")).run(sockets=[listener])
    return 0


def wait_start(directory, job):
    deadline = NOW() + 150
    while NOW() < deadline:
        if (directory / "startup.json").exists():
            return json.loads((directory / "startup.json").read_text())
        if (directory / "error").exists():
            raise RuntimeError((directory / "error").read_text(encoding="utf8"))
        if not job.pids():
            raise RuntimeError("隔离后端已退出，见本次 service.log。")
        time.sleep(.12)
    raise TimeoutError("后端预热超过 150 秒。")


def create_meeting(web, mid, mode):
    url = f"/v2/meetings/{mid}"
    web.post("/v2/meetings", json={"meeting_id": mid, "title": "ASR 标准样本",
             "expected_duration_seconds": 60, "track_count": 1}).raise_for_status()
    web.put(url + "/preparation", json={
        "input_source": "microphone", "notice_acknowledged": True, "input_device_id": "pcm-replay",
        "input_device_name": "WAV 直注", "preset_id": "general", "hotwords": [], "focus_points": [],
        "output_format": "standard", "proactive_suggestion_policy": "low_frequency",
        "correction_mode": mode}).raise_for_status()


async def listen(ws, result, started):
    counts = result["ws_events"]
    async for raw in ws:
        event = json.loads(raw)
        kind = event.get("event_type", "")
        counts[kind] = counts.get(kind, 0) + 1
        elapsed = NOW() - started
        if kind == "asr_ready" and event.get("ready") is True:
            result.setdefault("ready_s", elapsed)
            result["ready_mode"] = event.get("effective_correction_mode")
        if kind in ("final", "partial", "transcript_final", "transcript_partial") and event.get("text"):
            result.setdefault("first_text_s", elapsed)
            if PLACEHOLDER.search(event["text"]):
                result["placeholder_detected"] = True
        if event.get("effective_correction_mode"):
            result["observed_modes"][event["effective_correction_mode"]] += 1
        if kind == "error":
            result["ws_errors"].append(event.get("error_code", "unknown_error"))
        if kind == "end_of_stream":
            return


async def stream(port, mid, frames, result, inspect):
    import websockets
    url = f"ws://127.0.0.1:{port}/live/asr/stream/ws/{mid}?audio_source=simulated_realtime_wav"
    started = NOW()
    async with websockets.connect(url, proxy=None, open_timeout=8, close_timeout=3) as ws:
        async with asyncio.TaskGroup() as tasks:
            reader = tasks.create_task(listen(ws, result, started))
            begin = NOW()
            for offset in range(0, len(frames), 6400):
                chunk = frames[offset:offset + 6400]
                await ws.send(chunk)
                result["sent_frames"] += len(chunk) // 4
                if "during" not in result and offset + len(chunk) >= min(512000, len(frames) // 2):
                    result["during"] = await asyncio.to_thread(inspect)
                await asyncio.sleep(max(0, begin + (offset + len(chunk)) / 64000 - NOW()))
            result["send_elapsed_s"] = NOW() - begin
            await ws.send("END")
            await asyncio.wait_for(reader, 90)


def json_get(web, path):
    response = web.get(path)
    response.raise_for_status()
    return response.json()


def gather(web, mid, result):
    base = f"/v2/meetings/{mid}"
    result["end_http"] = web.post(base + "/end", json={"action": "end_and_review"}).status_code
    snapshot = json_get(web, base + "/snapshot")
    events = json_get(web, f"/live/asr/sessions/{mid}/events")
    result.update((key, events.get(key)) for key in ("provider", "provider_mode", "is_mock",
                  "asr_fallback_used", "degradation_reasons", "non_empty_final_count"))
    result["audio_status"] = snapshot["audio"]["status"]
    rows = snapshot.get("segments", [])
    segments = [row.get("raw_text") or row.get("text") or "" for row in rows]
    text = "".join(segments)
    result["placeholder_detected"] |= any(PLACEHOLDER.search(segment) for segment in segments)
    result.update(segments=len(rows), raw_transcript=text, han_chars=len(re.findall(r"[\u3400-\u9fff]", text)))
    if result["standard_fixture"]:
        result["facts"] = {k: bool(re.search(v, text)) for k, v in FACTS.items()}
    finals = [e["payload"] for e in events["events"] if e.get("event_type") == "transcript_final"]
    result["refinement"] = dict(Counter(p.get("refinement_reason") or p.get("refinement_status")
                                        or "unknown" for p in finals))
    result["offline_refined_segments"] = sum(p.get("refinement_status") == "refined" for p in finals)
    result["buffer_overflow"] = "asr_ready_buffer_overflow" in [
        *(result["degradation_reasons"] or []), *result["ws_errors"]]
    audio = web.get(f"/live/asr/sessions/{mid}/audio.wav")
    result["playback_http"] = audio.status_code
    if audio.status_code in (200, 206):
        with wave.open(io.BytesIO(audio.content)) as saved:
            result["saved_s"] = saved.getnframes() / saved.getframerate()
            result["duration_error_pct"] = abs(result["saved_s"] - result["source_s"]) / result["source_s"] * 100
    result["exports"] = {}
    for fmt in ("markdown", "docx", "json"):
        response = web.get(base + "/export", params={"format": fmt})
        valid = bool(response.content)
        if response.status_code == 200 and fmt == "docx":
            valid = zipfile.is_zipfile(io.BytesIO(response.content))
        if response.status_code == 200 and fmt == "json":
            valid = isinstance(response.json(), dict)
        result["exports"][fmt] = {"http": response.status_code, "valid": valid}


def checks(result, prewarmed):
    ready = result.get("ready_s", float("inf"))
    minimum = 4 if result["standard_fixture"] else 1
    tested = {
        "ready_under_3s": ready < 3, "prewarmed_under_1s": not prewarmed or ready < 1,
        "real_provider": result.get("is_mock") is False and result.get("provider_mode") == "real"
            and result.get("provider") == result["expected_provider"] and result.get("asr_fallback_used") is False,
        "ready_mode": result.get("ready_mode") == result["requested_mode"],
        "formal_segments": min(result.get("segments", 0), result.get("non_empty_final_count") or 0) >= minimum,
        "nonempty_chinese": result["han_chars"] > 0,
        "no_placeholder": not result["placeholder_detected"],
        "sent_exact_source": result["sent_frames"] == result["source_frames"],
        "no_stream_loss": not result["buffer_overflow"] and not result["ws_errors"]
            and result["ws_events"].get("end_of_stream") == 1,
        "ended": result.get("end_http") == 200,
        "saved_audio": result.get("audio_status") == "saved" and result.get("duration_error_pct", float("inf")) <= 1,
        "playable": result.get("playback_http") in (200, 206),
        "exports": all(v["http"] == 200 and v["valid"] for v in result["exports"].values()),
    }
    if result["standard_fixture"]:
        tested["full_facts"] = result["han_chars"] >= 75 and all(result["facts"].values())
    return tested


def scenario(web, port, frames, source, mode, job, report):
    mid = "gate-" + uuid.uuid4().hex
    result = {**source, "meeting_id": mid, "requested_mode": mode, "sent_frames": 0,
              "placeholder_detected": False, "baseline_only": mode == "local_and_llm",
              "observed_modes": Counter(), "ws_events": {}, "ws_errors": [], "exceptions": []}
    try:
        result["preparation"] = observer.prepare(web, report["engine"])
        result["expected_provider"] = "funasr_realtime" if report["engine"] == "funasr_pytorch" else report["engine"]
        create_meeting(web, mid, mode)
        asyncio.run(asyncio.wait_for(stream(port, mid, frames, result, lambda: observer.snapshot(web, job, report)), result["source_s"] + 105))
    except Exception as exc:
        result["exceptions"].append(str(exc))
    try:
        gather(web, mid, result)
        result["checks"] = checks(result, prewarmed=True)
    except Exception as exc:
        result["exceptions"].append(str(exc))
    result["sent_s"] = result["sent_frames"] / 16000
    chain_ok = bool(result.get("checks")) and all(result["checks"].values()) and not result["exceptions"]
    if result["baseline_only"]:
        refined = result.get("offline_refined_segments", 0)
        result["offline_outcome"] = ("fully_refined" if refined and refined == result.get("segments")
                                     else "partially_refined" if refined else "no_refined_segments")
        result["pipeline_checks_passed"] = chain_ok
    else:
        result["passed"] = chain_ok
    return result


def execute(options, report):
    import httpx
    if os.name != "nt" or not 1024 <= options.port <= 65535 or options.port == 8768:
        raise ValueError("须在 Windows 上使用非 8768 的独立端口（1024–65535）。")
    if options.engine == "funasr_pytorch" and not (MODELS / "online/model.pt").is_file():
        raise ValueError("缺少已有在线 FunASR 模型，门禁不会下载。")
    OUT.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="session-", dir=OUT))
    (directory / "engine").write_text(options.engine)
    report.update(engine=options.engine, directory=str(directory), port=options.port, frame_ms=100, physical_microphone=False, remote_llm=False)
    frames, source = prepare_input(options.wav, directory, report)
    job = OwnedJob()
    try:
        started = NOW()
        program = BACKEND / ".venv/Scripts/python.exe"
        report["launcher_pid"] = job.launch([str(program), "-B", str(Path(__file__).resolve()), "--serve",
                                             str(directory), str(options.port)], clean_env(directory), directory)
        report.update(wait_start(directory, job))
        report["startup_elapsed_s"] = NOW() - started
        with httpx.Client(base_url=f"http://127.0.0.1:{options.port}", trust_env=False, timeout=90) as web:
            for url in ("/workbench", "/v2/meetings", "/v2/notes"):
                web.get(url).raise_for_status()
            report["idle"] = observer.snapshot(web, job, report)
            for mode in ("llm_only", "local_and_llm"):
                report[mode] = scenario(web, options.port, frames, source, mode, job, report)
                report[mode]["after_release"] = observer.wait_for_release(web, job, report)
        report["lifecycle_passed"] = observer.check_lifecycle(report)
        verify_tail = options.engine == "sherpa_xasr_960" and source["standard_fixture"]
        tail = all(report[mode].get("facts", {}).get("closing") for mode in ("llm_only", "local_and_llm"))
        report["tail_passed"] = tail if verify_tail else None
        report["passed"] = report["llm_only"]["passed"] and report["lifecycle_passed"] and (not verify_tail or tail)
    finally:
        job.close(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("sherpa_xasr_960", "funasr_pytorch"), default="sherpa_xasr_960")
    parser.add_argument("--wav", type=Path, help="原样发送指定中文 PCM16 WAV；省略时生成含 2 秒尾静音的标准输入")
    parser.add_argument("--port", type=int, default=8778)
    result = {"schema": "asr_regression_gate.v4", "passed": False}
    try:
        execute(parser.parse_args(), result)
    except (Exception, KeyboardInterrupt) as exc:
        result.update(passed=False, error=f"{type(exc).__name__}: {exc}")
    result["exit_code"] = 0 if result["passed"] else 1
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return result["exit_code"]


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--serve":
        sys.exit(serve(Path(sys.argv[2]).resolve(), int(sys.argv[3])))
    sys.exit(main())
