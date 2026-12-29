"""Construct the explicitly opted-in user for real-time coach scenarios."""

import os

from fastapi.testclient import TestClient

from meeting_copilot_web_mvp.app import create_app


def select_legacy_coach(monkeypatch, profile):
    """Exercise typed Pi publications and structured intelligence independently of V2."""
    monkeypatch.setenv("MEETING_COPILOT_COACH_RUNTIME", "pi_legacy")
    monkeypatch.setenv("MEETING_COPILOT_COACH_PROFILE", profile)


def create_app_with_pi_enabled(**kwargs):
    # These fixtures exercise the pre-v2 policy, including offline history
    # and injected runtimes. conftest restores the environment after each case.
    os.environ["MEETING_COPILOT_COACH_RUNTIME"] = "pi_legacy"
    app = create_app(**kwargs)
    client = TestClient(app)
    try:
        client.patch("/settings/pi-coach", json={"enabled": True}).raise_for_status()
    finally:
        client.close()
    return app
