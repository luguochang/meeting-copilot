"""Web provider switch contracts. All configuration and credentials stay in memory."""
from secrets import token_hex

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.routers.provider_health import ProviderHealthMixin
from meeting_copilot_web_mvp.services.application_setup import ApplicationSetupMixin
from meeting_copilot_web_mvp.services.provider_configuration import WebProviderConfigurationMixin


CONFIG_URL = "/providers/config"
RELAY = "https://relay.example"
DEEPSEEK = "https://api.deepseek.com"
MAIN = "deepseek-flash"


class MemoryStore:
    def __init__(self):
        self.record = None

    def load(self):
        return self.record

    def save(self, config):
        self.record = config.copy()


class ProviderEndpoints(WebProviderConfigurationMixin, ProviderHealthMixin):
    def __init__(self):
        self.app = FastAPI()
        self.app.state.web_provider_config_store = MemoryStore()
        self.app.put(CONFIG_URL)(self.put_web_provider_config)
        self.app.get(CONFIG_URL)(self.get_web_provider_config)


@pytest.fixture
def web(monkeypatch):
    monkeypatch.setattr(llm_service, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.delenv("MEETING_COPILOT_DESKTOP_RUNTIME", raising=False)
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", RELAY)
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", token_hex(16))
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "old-env-main")
    monkeypatch.setenv(llm_service.REALTIME_MODEL_ENV, "old-env-realtime")
    monkeypatch.setenv(llm_service.CORRECTION_MODEL_ENV, "old-env-correction")
    monkeypatch.setenv("LLM_GATEWAY_API_STYLE", "responses")
    with TestClient(ProviderEndpoints().app) as client:
        yield client


@pytest.fixture
def saved_relay(web):
    response = web.put(CONFIG_URL, json={
        "base_url": RELAY,
        "api_key": token_hex(16),
        "model": "old-main",
        "realtime_model": "old-realtime",
        "correction_model": "old-correction",
        "api_style": "responses",
    })
    assert response.status_code == 200
    return web


def assert_follows_main(client, saved):
    assert saved.status_code == 200
    for response in (saved, client.get(CONFIG_URL)):
        body = response.json()
        assert "api_key" not in body
        assert body["model"] == body["realtime_model"] == body["correction_model"] == MAIN
        assert body["api_style"] == "chat_completions"
        for field in ("realtime_model", "correction_model"):
            assert body[f"{field}_source"] == "general_model_fallback"
            assert not body[f"{field}_explicit"]
            assert client.app.state.web_provider_config_store.load()[field] is None
    config = llm_service.LlmConfig.from_env()
    for selected in (config, llm_service.realtime_config(config), llm_service.correction_config(config)):
        assert selected.model == MAIN
        assert selected.api_style == "chat_completions"


@pytest.mark.parametrize("overrides", [{}, {"realtime_model": None, "correction_model": None}])
def test_switch_to_deepseek_drops_old_origin_even_if_fields_are_absent(saved_relay, overrides):
    result = saved_relay.put(CONFIG_URL, json={
        "base_url": DEEPSEEK, "model": MAIN, "api_key": token_hex(16), **overrides,
    })
    assert_follows_main(saved_relay, result)


def test_cleared_overrides_stay_cleared_when_restored_from_store(saved_relay):
    result = saved_relay.put(CONFIG_URL, json={
        "base_url": DEEPSEEK, "model": MAIN, "api_key": token_hex(16),
        "realtime_model": None, "correction_model": None,
    })
    assert result.status_code == 200
    llm_service.clear_runtime_config()
    setup = ApplicationSetupMixin()
    setup.web_provider_config_store = saved_relay.app.state.web_provider_config_store
    setup.restore_provider()
    assert_follows_main(saved_relay, result)


def test_switch_from_process_environment_uses_new_models_and_style(web):
    assert web.get(CONFIG_URL).json()["api_style"] == "responses"
    result = web.put(CONFIG_URL, json={"base_url": DEEPSEEK, "model": MAIN, "api_key": token_hex(16)})
    assert_follows_main(web, result)


def test_legacy_same_origin_keeps_omitted_correction_but_null_clears(saved_relay):
    same_origin = {"base_url": "https://RELAY.example:443/v1/", "model": MAIN}
    legacy = saved_relay.put(CONFIG_URL, json=same_origin)
    assert legacy.status_code == 200
    assert legacy.json()["correction_model"] == "old-correction"
    updated = saved_relay.put(CONFIG_URL, json={**same_origin, "correction_model": None, "realtime_model": None})
    assert_follows_main(saved_relay, updated)


def test_explicit_new_origin_protocol_and_model_overrides_are_kept(saved_relay):
    selected = {
        "base_url": "https://another-relay.example",
        "model": "new-main",
        "api_style": "responses",
        "realtime_model": "new-realtime",
        "correction_model": "new-correction",
    }
    result = saved_relay.put(CONFIG_URL, json={**selected, "api_key": token_hex(16)})
    assert result.status_code == 200
    for field, expected in selected.items():
        assert result.json()[field] == expected


def test_switch_without_new_secret_remains_blocked_and_preserves_old_config(saved_relay):
    result = saved_relay.put(CONFIG_URL, json={"base_url": DEEPSEEK, "model": MAIN})
    assert result.status_code == 422
    assert result.json()["detail"]["error"] == "api_key_required_for_new_origin"
    original = saved_relay.get(CONFIG_URL).json()
    assert original["model"] == "old-main"
    assert original["api_style"] == "responses"
