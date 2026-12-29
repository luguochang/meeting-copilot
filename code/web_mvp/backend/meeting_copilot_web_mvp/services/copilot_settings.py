"""Selection of the Python copilot and its optional legacy bridge."""

from __future__ import annotations

import os


def legacy_runtime() -> bool:
    # The historical REALTIME_COACH_RUNTIME=pi is still set by some launchers.
    # It must never implicitly opt the user into a Node.js dependency.
    return os.getenv("MEETING_COPILOT_COACH_RUNTIME", "").strip().lower() == "pi_legacy"


def experimental_pi_visible() -> bool:
    """Compatibility flag for old web clients. The switch is always discoverable."""
    return True


def coach_profile() -> str:
    profile = os.getenv("MEETING_COPILOT_COACH_PROFILE", "").strip().lower()
    return profile if profile in {"legacy", "participation"} else "copilot_v2"


def coach_requested(host) -> bool:
    # Standalone provider endpoints may be embedded without a settings store.
    read = getattr(host, "_current_settings", None)
    return read()["suggestions"]["pi_coach_enabled"] if read else True


def coach_available() -> bool:
    from ..llm_service import LlmConfig
    from .runtime_policy import _coach_enabled_by_environment

    if not _coach_enabled_by_environment():
        return False
    try:
        config = LlmConfig.from_env()
    except (TypeError, ValueError):
        return False
    return config is not None and not config.is_mock
