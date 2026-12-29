"""R1: effective settings are independent of the experimental and legacy Pi flags."""
from secrets import token_hex

import pytest
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import llm_service, pi_coach_runtime
from meeting_copilot_web_mvp.app import create_app


@pytest.fixture
def settings_env(monkeypatch):
    for name in (
        "MEETING_COPILOT_SHOW_EXPERIMENTAL_PI", "MEETING_COPILOT_COACH_RUNTIME",
        "MEETING_COPILOT_REALTIME_COACH_ENABLED", "MEETING_COPILOT_COACH_PROFILE",
        "MEETING_COPILOT_DESKTOP_RUNTIME",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MEETING_COPILOT_PI_BRIDGE_PREWARM", "1")
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_RUNTIME", "pi")
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://fixture.invalid/v1")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", token_hex(12))
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "fixture")
    return monkeypatch


@pytest.mark.parametrize("old_runtime", ["pi", "direct"])
def test_python_default_ignores_legacy_prewarm_and_uses_no_node(tmp_path, settings_env, old_runtime):
    settings_env.setenv("MEETING_COPILOT_REALTIME_COACH_RUNTIME", old_runtime)

    def must_not_discover_node():
        pytest.fail("Default Python profile attempted to discover a Node bridge")

    settings_env.setattr(pi_coach_runtime, "default_pi_bridge_command", must_not_discover_node)
    with TestClient(create_app(data_dir=tmp_path, prewarm_funasr=False)) as client:
        assert client.app.state.pi_coach_prewarm["attempted"] is False
        config = client.get("/providers/config").json()
        assert config["experimental_pi_visible"] and config["realtime_coach_enabled"]
        status = client.get("/providers/status").json()
        assert config["realtime_coach_runtime"] == "python"
        assert not status["provider_lanes"]["pi_realtime"]["enabled"]
        assert not status["provider_lanes"]["pi_deep"]["enabled"]
        assert client.get("/settings/pi-coach").json() == {"enabled": True, "available": True}
        client.post("/v2/meetings", json={"meeting_id": "configured"}).raise_for_status()
        assert client.get("/v2/meetings/configured/snapshot").json()["copilot_v2"]["enabled"]


def test_effective_setting_accounts_for_provider_and_environment(tmp_path, settings_env):
    settings_env.delenv("LLM_GATEWAY_API_KEY")
    with TestClient(create_app(data_dir=tmp_path, prewarm_funasr=False)) as client:
        config = client.get("/providers/config").json()
        assert config["realtime_coach_requested"] and not config["realtime_coach_enabled"]
        client.post("/v2/meetings", json={"meeting_id": "offline"}).raise_for_status()
        assert not client.get("/v2/meetings/offline/snapshot").json().get("copilot_v2")
        settings_env.setenv("LLM_GATEWAY_API_KEY", token_hex(12))
        assert client.get("/providers/config").json()["realtime_coach_enabled"]
        settings_env.setenv("MEETING_COPILOT_REALTIME_COACH_ENABLED", "off")
        assert not client.get("/providers/config").json()["realtime_coach_enabled"]
        assert not client.patch("/settings/pi-coach", json={"enabled": True}).json()["enabled"]


def test_provider_and_settings_use_one_persistent_preference(tmp_path, settings_env):
    data = {"base_url": "https://fixture.invalid/v1", "model": "fixture"}
    with TestClient(create_app(data_dir=tmp_path, prewarm_funasr=False)) as client:
        response = client.put("/providers/config", json={**data, "realtime_coach_enabled": False})
        assert response.is_success
        assert response.json()["realtime_coach_enabled"] is False
        assert response.json()["realtime_coach_requested"] is False
        assert not client.get("/settings/pi-coach").json()["enabled"]
        assert not client.put("/providers/config", json=data).json()["realtime_coach_enabled"]
    llm_service.clear_runtime_config()
    with TestClient(create_app(data_dir=tmp_path, prewarm_funasr=False)) as client:
        assert not client.get("/providers/config").json()["realtime_coach_enabled"]
        assert client.patch("/settings/pi-coach", json={"enabled": True}).json()["enabled"]
        assert client.get("/providers/config").json()["realtime_coach_enabled"]


def test_only_explicit_legacy_runtime_permits_automatic_node_discovery(settings_env):
    from meeting_copilot_web_mvp.services.copilot_settings import legacy_runtime

    settings_env.setattr(pi_coach_runtime, "default_pi_bridge_command", lambda: ["legacy-fixture"])
    settings_env.setenv("MEETING_COPILOT_COACH_RUNTIME", "pi")
    assert not legacy_runtime()
    assert not pi_coach_runtime.PiCoachSidecar().available
    settings_env.setenv("MEETING_COPILOT_COACH_RUNTIME", "pi_legacy")
    assert legacy_runtime()
    assert pi_coach_runtime.PiCoachSidecar().available
