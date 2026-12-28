"""Construct the explicitly opted-in user for real-time coach scenarios."""

from fastapi.testclient import TestClient

from meeting_copilot_web_mvp.app import create_app


def create_app_with_pi_enabled(**kwargs):
    app = create_app(**kwargs)
    client = TestClient(app)
    try:
        client.patch("/settings/pi-coach", json={"enabled": True}).raise_for_status()
    finally:
        client.close()
    return app
