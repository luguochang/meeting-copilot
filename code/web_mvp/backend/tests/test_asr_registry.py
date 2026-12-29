"""Registry checks do not start workers or read any model."""
import subprocess
import sys
from pathlib import Path

import pytest

from meeting_copilot_web_mvp.asr.engine_lifecycle import EngineController
from meeting_copilot_web_mvp.asr.engine_registry import EngineError, FUNASR, SHERPA, engine_spec
from meeting_copilot_web_mvp.asr.protocol import AsrEngineProtocol
from meeting_copilot_web_mvp.asr.registry import (
    get_asr_engine, list_asr_engines, register_asr_engine, unregister_asr_engine,
)
from meeting_copilot_web_mvp.asr.sidecar_manager import get_recognizer


def test_default_engine_is_the_only_active_strategy(tmp_path):
    engine = get_asr_engine()
    assert isinstance(engine, AsrEngineProtocol)
    assert engine.engine_id == SHERPA and get_asr_engine(SHERPA) is engine
    assert list_asr_engines() == (engine,)
    assert engine.prepare(tmp_path) == engine_spec(SHERPA, tmp_path)
    assert {x.engine_id for x in list_asr_engines(include_legacy=True)} == {FUNASR, SHERPA}
    assert get_asr_engine(FUNASR) not in list_asr_engines()
    with pytest.raises(EngineError):
        get_asr_engine("unknown")


def test_registry_lookup_does_not_import_optional_runtime():
    code = """
import sys
from meeting_copilot_web_mvp.asr.registry import get_asr_engine, list_asr_engines
assert list_asr_engines() == (get_asr_engine(),)
assert not any(name.endswith('funasr_legacy.engine') for name in sys.modules)
assert get_asr_engine('funasr_pytorch').engine_id == 'funasr_pytorch'
assert not {'torch', 'funasr', 'sherpa_onnx'} & sys.modules.keys()
"""
    subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(__file__).parents[1],
                   timeout=20, check=True, capture_output=True)


class ExampleEngine:
    engine_id = "fixture_local"
    display_name = "Test plugin"

    def prepare(self, data_dir=None):
        return get_asr_engine().prepare(data_dir)

    def create_stream_session(self, session_id):
        return ("session", session_id)

    def transcribe_file(self, audio_path, timeout, **kwargs):
        return {"source": audio_path.name}

    def health(self, data_dir=None):
        return "test-1", ""


def test_plugin_is_used_by_the_capture_controller(tmp_path, monkeypatch):
    plugin = ExampleEngine()
    monkeypatch.setenv("MEETING_COPILOT_ASR_ENGINE", plugin.engine_id)
    register_asr_engine(plugin)
    try:
        with pytest.raises(ValueError):
            register_asr_engine(plugin)
        controller = EngineController(tmp_path)
        try:
            assert controller.capture_engine == plugin.engine_id
            assert controller.status()["model_version"] == "test-1"
            with controller.capture():
                assert get_recognizer("s1") == ("session", "s1")
            assert get_asr_engine(plugin.engine_id).transcribe_file(Path("sample.wav"), 10)["source"] == "sample.wav"
        finally:
            controller.close()
    finally:
        unregister_asr_engine(plugin.engine_id)
    with pytest.raises(EngineError):
        get_asr_engine(plugin.engine_id)


def test_builtin_registration_is_protected():
    with pytest.raises(ValueError):
        register_asr_engine(get_asr_engine())
    with pytest.raises(ValueError):
        unregister_asr_engine(SHERPA)
    with pytest.raises(TypeError):
        register_asr_engine(object())
