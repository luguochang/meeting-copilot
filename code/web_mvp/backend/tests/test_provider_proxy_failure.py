"""Provider connection diagnostics without credentials, an external service or a database."""

import socket
import ssl

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import llm_service, provider_config_runtime
from meeting_copilot_web_mvp.llm_lane_locks import LaneLockRegistry
from meeting_copilot_web_mvp.realtime_provider_circuit import RealtimeProviderCircuit
from meeting_copilot_web_mvp.services.app_constants import REALTIME_PROVIDER_CIRCUIT_SCOPES
from meeting_copilot_web_mvp.services.provider_lanes import ProviderLanesMixin
from meeting_copilot_web_mvp.services.provider_verification import ProviderVerificationMixin

HINT = "本地代理地址连接失败，请检查代理或移除 LLM_GATEWAY_PROXY_URL"
REMOTE = "https://provider.invalid"


class Probe(ProviderVerificationMixin, ProviderLanesMixin):
    def __init__(self, base_url, style):
        self.config = llm_service.LlmConfig(base_url, "", "probe", api_style=style, timeout_seconds=3)
        self.provider_probe_cache = {}
        self.text_probe_cache = {}
        self.llm_lane_locks = LaneLockRegistry()
        self.realtime_provider_circuits = {lane: RealtimeProviderCircuit() for lane in REALTIME_PROVIDER_CIRCUIT_SCOPES}

    def _require_probe_configuration(self):
        return self.config

    def _enforce_llm_budget(self, *args, **kwargs):
        pass


def probe_failure(base_url=REMOTE, style="chat_completions", scope="text"):
    app = FastAPI()
    service = Probe(base_url, style)
    app.post("/providers/llm/probe")(service.probe_llm_provider)
    with TestClient(app) as client:
        result = client.post(f"/providers/llm/probe?scope={scope}", headers={"x-meeting-copilot-verification": "1"})
    assert service.llm_lane_locks.active_lock_count == 0
    assert result.status_code == 502
    detail = result.json()["detail"]
    assert detail["error"] == "llm_probe_failed"
    return detail


@pytest.mark.parametrize(("style", "scope"), [("chat_completions", "text"), ("responses", "pi_tool_call")])
def test_closed_local_proxy_gets_actionable_message(monkeypatch, style, scope):
    # Exercise HTTPX and the redacted llm_service wrapper against a bound, non-listening socket.
    create = socket.create_connection
    attempted = []
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        host, port = reserved.getsockname()

        def connect(address, *args, **kwargs):
            assert address == (host, port)
            attempted.append(address)
            return create(address, *args, **kwargs)

        monkeypatch.setattr(socket, "create_connection", connect)
        monkeypatch.setenv("LLM_GATEWAY_PROXY_URL", f"http://{host}:{port}")
        monkeypatch.setattr(provider_config_runtime, "mark_probe_started", lambda config: None)
        monkeypatch.setattr(provider_config_runtime, "mark_probe_failed", lambda config: None)
        detail = probe_failure(style=style, scope=scope)
    assert attempted == [(host, port)]
    assert detail["error_type"] == "LlmProviderTransportError"
    assert detail["message"] == HINT


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout, ConnectionRefusedError])
def test_local_proxy_connect_failures_are_sanitized(monkeypatch, error):
    def fail(config):
        raise error("diagnostic-must-never-leak")

    monkeypatch.setenv("LLM_GATEWAY_PROXY_URL", "http://localhost:7892")
    monkeypatch.setattr(llm_service, "probe_text_gateway", fail)
    detail = probe_failure()
    assert detail["message"] == HINT
    assert "diagnostic-must-never-leak" not in str(detail)


@pytest.mark.parametrize(("proxy", "target", "error"), [
    ("", REMOTE, httpx.ConnectError("offline")),
    ("http://127.0.0.1:7892", "http://127.0.0.1:8080", httpx.ConnectError("offline")),
    ("http://localhost:7892", "https://localhost", httpx.ConnectError("offline")),
    ("http://[::1]:7892", "http://[::1]:8080", httpx.ConnectError("offline")),
    ("https://relay.invalid", REMOTE, httpx.ConnectError("offline")),
    ("http://127.0.0.1:7892", REMOTE, llm_service.LlmProviderHttpError(401)),
    ("http://127.0.0.1:7892", REMOTE, httpx.ReadTimeout("slow reply")),
    ("http://127.0.0.1:7892", REMOTE, httpx.ProxyError("tunnel rejected")),
])
def test_unrelated_failures_keep_original_message(monkeypatch, proxy, target, error):
    def fail(config):
        raise error

    monkeypatch.setenv("LLM_GATEWAY_PROXY_URL", proxy)
    monkeypatch.setattr(llm_service, "probe_text_gateway", fail)
    assert probe_failure(target)["message"] == llm_service.provider_failure_message(error)


def test_tls_after_proxy_connect_is_not_a_proxy_address_failure(monkeypatch):
    def fail(config):
        raise httpx.ConnectError("tls") from ssl.SSLCertVerificationError()

    monkeypatch.setenv("LLM_GATEWAY_PROXY_URL", "http://localhost:7892")
    monkeypatch.setattr(llm_service, "probe_text_gateway", fail)
    assert probe_failure()["message"] != HINT


def test_upstream_rejection_wins_over_unrelated_connect_context(monkeypatch):
    def fail(config):
        try:
            raise httpx.ConnectError("previous request")
        except httpx.ConnectError:
            raise llm_service.LlmProviderHttpError(401) from None

    monkeypatch.setenv("LLM_GATEWAY_PROXY_URL", "http://localhost:7892")
    monkeypatch.setattr(llm_service, "probe_text_gateway", fail)
    assert "认证失败" in probe_failure()["message"]
