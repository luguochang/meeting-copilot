from __future__ import annotations

import time
from typing import Any, Literal

from meeting_copilot_web_mvp import llm_service


class ProviderLanesMixin:
    def _close_created_sqlite_repositories(self) -> None:
        for sqlite_repository in reversed(self.sqlite_repositories):
            sqlite_repository.close()

    def _text_probe_key(self, config: llm_service.LlmConfig | None) -> tuple[str, str, str, str, int] | None:
        if config is None:
            return None
        return (
            config.base_url,
            config.model,
            config.api_style,
            config.provider_label,
            llm_service.runtime_config_generation(),
        )

    def _text_probe_status(self, config: llm_service.LlmConfig | None) -> str:
        return (
            self.text_probe_cache.get("status", "not_run")
            if self._text_probe_key(config) == self.text_probe_cache.get("key")
            else "not_run"
        )

    def _provider_client_for_lane(
        self,
        lane: Literal["general", "realtime", "answer", "deep", "correction"],
    ) -> Any:
        if lane != "general" and getattr(self.app.state, "provider_lane_legacy_client_injection", False):
            legacy_client = getattr(self.app.state, "streaming_llm_client", None)
            if legacy_client is not None:
                return legacy_client
        attribute = {
            "general": "streaming_llm_client",
            "realtime": "realtime_llm_client",
            "answer": "answer_llm_client",
            "deep": "deep_llm_client",
            "correction": "correction_llm_client",
        }[lane]
        client = getattr(self.app.state, attribute, None)
        if client is not None:
            return client
        # Before lifespan startup, focused unit tests may inject only the
        # legacy client. Production startup always creates all three pools.
        return getattr(self.app.state, "streaming_llm_client", None)

    def _sync_realtime_provider_reservations(self) -> set[str]:
        """Mirror open delta intelligence jobs into realtime lane state."""

        if self.v2_persistence is None:
            self.provider_lane_registry.sync_realtime_work(set())
            return set()
        now_ms = time.time_ns() // 1_000_000
        open_jobs = [
            job
            for job in self.v2_persistence.list_jobs(lane="intelligence")
            if str(job.get("id") or "")
            and str(job.get("status") or "") in {"pending", "running", "retry_wait"}
            and not self._profile_disables_automatic_job(job)
            and str(job.get("trigger_type") or "delta")
            not in {"task_due", "user_request", "answer_ready", "discussion_update"}
            and (
                str(job.get("status") or "") == "running"
                or job.get("deadline_at_ms") is None
                or int(job.get("deadline_at_ms") or 0) > now_ms
            )
        ]
        open_job_ids = {str(job.get("id") or "") for job in open_jobs}
        self.provider_lane_registry.sync_realtime_work(open_job_ids)
        return open_job_ids

    def _sync_deep_provider_reservations(self) -> set[str]:
        """Mirror open explicit/deferred jobs into the independent deep lane."""

        if self.v2_persistence is None:
            self.provider_lane_registry.sync_deep_work(set())
            return set()
        now_ms = time.time_ns() // 1_000_000
        open_job_ids = {
            str(job.get("id") or "")
            for job in self.v2_persistence.list_jobs(lane="intelligence")
            if str(job.get("id") or "")
            and str(job.get("status") or "") in {"pending", "running", "retry_wait"}
            and not self._profile_disables_automatic_job(job)
            and str(job.get("trigger_type") or "") in {"task_due", "user_request", "answer_ready", "discussion_update"}
            and (job.get("request_context") or {}).get("task_mode") != "discussion_state"
            # Keep a running job reserved even after its realtime deadline.
            # Its in-process Provider call cannot be forcefully interrupted;
            # pruning the reservation here would let correction overlap that
            # call before the intelligence handler's ``finally`` releases it.
            and (
                str(job.get("status") or "") == "running"
                or job.get("deadline_at_ms") is None
                or int(job.get("deadline_at_ms") or 0) > now_ms
            )
        }
        self.provider_lane_registry.sync_deep_work(open_job_ids)
        return open_job_ids
