"""Light file import policy and JSONL protocol, independent of installed model weights."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path
import wave

import pytest
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import app, asr_resource_guard, batch_transcribe, runtime_paths
from meeting_copilot_web_mvp.asr import engine_registry
from meeting_copilot_web_mvp.services import file_asr_profile, sherpa_batch_transcribe as sherpa


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    """Use temporary pins and plain files only. These are not speech recognition tests."""
    models = tmp_path / "本地 模型"
    folder = models / runtime_paths.SHERPA_MODEL_FOLDER
    folder.mkdir(parents=True)
    pins = {}
    for name in engine_registry.SHERPA_XASR_FILES:
        payload = name.encode()
        (folder / name).write_bytes(payload)
        pins[name] = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(engine_registry, "SHERPA_XASR_FILES", pins)
    monkeypatch.setenv("MEETING_COPILOT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEETING_COPILOT_SHERPA_PYTHON", sys.executable)
    monkeypatch.setenv("MEETING_COPILOT_SHERPA_WORKER", str(tmp_path / "worker.py"))
    (tmp_path / "worker.py").touch()
    for name in ("MEETING_COPILOT_RUNTIME_CONFIG", "MEETING_COPILOT_RUNTIME_MANIFEST",
                 "MEETING_COPILOT_ENABLE_LEGACY_FUNASR", runtime_paths.SHERPA_MODEL_ENV,
                 *file_asr_profile._COMPONENT_ENV.values()):
        monkeypatch.delenv(name, raising=False)
    runtime_paths.write_runtime_config(tmp_path, models)
    monkeypatch.setattr(batch_transcribe, "_get_ffmpeg", lambda **kwargs: None)
    return folder


def test_opt_in_is_read_only_and_explicit(monkeypatch, tmp_path, inventory):
    client = TestClient(app.create_app(data_dir=tmp_path))
    for value in (None, "0", "true", "1"):
        if value is not None:
            monkeypatch.setenv("MEETING_COPILOT_ENABLE_LEGACY_FUNASR", value)
        assert client.get("/providers/asr/engine").json()["legacy_funasr_visible"] is (value == "1")
        result = client.get("/providers/asr/runtime").json()
        assert result["legacy_funasr_visible"] is (value == "1")
        assert result["engine"]["legacy_funasr_visible"] is (value == "1")
        assert batch_transcribe.capability_status()["provider"] == sherpa.PROVIDER


def test_workspace_config_readiness_does_not_probe_legacy_memory(monkeypatch, tmp_path, inventory):
    monkeypatch.setenv("MEETING_COPILOT_DATA_DIR", str(tmp_path / "another-instance"))
    monkeypatch.setattr(asr_resource_guard, "check_capacity", lambda *args: pytest.fail("legacy guard"))
    monkeypatch.setattr(asr_resource_guard, "cold_start_busy", lambda: pytest.fail("legacy cold start"))
    client = TestClient(app.create_app(data_dir=tmp_path))

    def check(ext):
        response = client.get("/v2/recording-import/readiness", params={"extension": ext})
        assert response.status_code == 200
        return response.json()

    assert check("wav")["state"] == "ready"
    assert check(".MP3")["reason"] == "converter_missing"
    monkeypatch.setattr(batch_transcribe, "_get_ffmpeg", lambda **kwargs: "ffmpeg")
    for extension in ("mp3", "m4a", "aac", "flac"):
        assert check(extension)["state"] == "ready"
        assert check(extension)["provider"] == sherpa.PROVIDER
    (inventory / "tokens.txt").write_text("bad bytes")
    assert check("wav")["reason"] == "sherpa_model_invalid"
    monkeypatch.setenv("MEETING_COPILOT_SHERPA_MODEL_DIR", str(tmp_path / "missing"))
    assert check("wav")["message"] == sherpa.MISSING_MODEL_MESSAGE
    assert check("wav")["state"] == "unavailable"


def test_installed_legacy_requires_opt_in(monkeypatch, tmp_path, inventory):
    for name, key in file_asr_profile._COMPONENT_ENV.items():
        path = tmp_path / name
        if name in {"funasr_python", "worker"}:
            path.touch()
        else:
            path.mkdir()
        monkeypatch.setenv(key, str(path))
    assert batch_transcribe.capability_status()["provider"] == sherpa.PROVIDER
    monkeypatch.setenv("MEETING_COPILOT_ENABLE_LEGACY_FUNASR", "1")
    assert batch_transcribe.capability_status()["provider"] == "local_funasr_batch"


def _audio(path, count):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, sherpa.RATE, 0, "NONE", "PCM"))
        out.writeframes(bytes(count * 2))
    return path


def test_frame_count_boundaries_and_only_final_snapshots(tmp_path):
    samples = 21 * sherpa.RATE + 11
    sent = io.BytesIO()
    ends = sherpa._feed(sent, "t", _audio(tmp_path / "test.wav", samples))
    assert ends == [0, 20 * sherpa.RATE, samples]
    events = [json.loads(row) for row in sent.getvalue().splitlines()]
    assert events[0]["audio_encoding"] == "pcm_s16le"
    assert sum(len(base64.b64decode(e["pcm_base64"])) for e in events if "pcm_base64" in e) == 2 * samples
    assert [e["command"] for e in events if e["command"] != "audio"] == [
        "start_session", "flush_utterance", "end_session", "shutdown",
    ]
    replies = io.BytesIO()

    def reply(kind, **fields):
        replies.write(json.dumps({"event_type": kind, "session_id": "t", **fields}).encode() + b"\n")

    reply("ready", provider=engine_registry.SHERPA, provider_mode="real", is_mock=False)
    reply("partial", segment_seq=1, text="草稿", partial_semantics="cumulative_snapshot")
    reply("partial", segment_seq=1, text="一", partial_semantics="terminal_snapshot")
    reply("utterance_boundary_complete", segment_seq=1, boundary_id="1")
    reply("final", segment_seq=2, text="二", partial_semantics="terminal_snapshot")
    reply("utterance_boundary_complete", segment_seq=2, boundary_id="2")
    reply("telemetry", input_samples=samples)
    reply("session_ended", status="completed")
    replies.seek(0)
    texts, received = sherpa._read(replies, "t")
    result = sherpa._report(texts, ends, "test")
    assert received == samples
    assert result["text"] == "一二"
    assert result["segments"] == [
        {"text": "一", "provider": sherpa.PROVIDER, "start_ms": 0, "end_ms": 20000},
        {"text": "二", "provider": sherpa.PROVIDER, "start_ms": 20000, "end_ms": 21001},
    ]


def test_timeout_reaps_only_owned_child_and_cleans_conversion(tmp_path, monkeypatch, inventory):
    (tmp_path / "worker.py").write_text("import time\ntime.sleep(30)\n")
    source = tmp_path / "meeting.mp3"
    source.write_bytes(b"test-input")
    converted = _audio(tmp_path / "meeting.16k.wav", sherpa.RATE)
    children = []
    popen = subprocess.Popen

    def spawn(command, **kwargs):
        assert command[1:3] == ["-I", "-B"]
        assert command[-1] == "--resident"
        assert not any(k.upper().endswith("_API_KEY") for k in kwargs["env"])
        children.append(popen(command, **kwargs))
        return children[-1]

    monkeypatch.setattr(batch_transcribe, "ensure_wav_16k_mono", lambda path: converted)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    with pytest.raises(subprocess.TimeoutExpired):
        batch_transcribe.transcribe_file_report(source, timeout=0.2, preserve_preprocessed=True)
    assert len(children) == 1 and children[0].poll() is not None
    assert not converted.exists()
    assert source.read_bytes() == b"test-input"


@pytest.mark.parametrize("failure", ["timeout", "invalid_audio", "spawn_error"])
def test_converter_only_removes_owned_output_on_failure(tmp_path, inventory, monkeypatch, failure):
    original = tmp_path / "meeting.mp3"
    original.write_bytes(b"original")
    sibling = tmp_path / "meeting.16k.wav"
    sibling.write_bytes(b"existing recording")
    outputs = []

    def fail(command, **kwargs):
        target = Path(command[-1])
        outputs.append(target)
        assert target != sibling and target.parent == tmp_path and target.exists()
        target.write_bytes(b"partial")
        if failure == "timeout":
            raise subprocess.TimeoutExpired("ffmpeg", 120)
        if failure == "spawn_error":
            raise OSError("failed to start")
        return subprocess.CompletedProcess(command, 1, "", "invalid audio")

    monkeypatch.setattr(batch_transcribe, "_get_ffmpeg", lambda **kwargs: "ffmpeg")
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises((RuntimeError, OSError)):
        batch_transcribe.transcribe_file_report(original, preserve_preprocessed=True)
    assert len(outputs) == 1 and not outputs[0].exists()
    assert original.read_bytes() == b"original" and sibling.read_bytes() == b"existing recording"
