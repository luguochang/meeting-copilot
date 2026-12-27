from __future__ import annotations

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.pi_coach_runtime import configured_coach_runtime

from .coach_capability import _coach_runtime_capability
from .draft_projection import _clear_ended_coach_projection
from .provider_policy import _realtime_provider_identity


class SnapshotCapabilitiesMixin:
    def _snapshot_intelligence_jobs(self, meeting_id):
        intelligence_jobs = [
            job for job in self.v2_persistence.list_jobs(meeting_id=meeting_id) if job.get("kind") == "intelligence"
        ]
        active_jobs = [job for job in intelligence_jobs if job.get("status") in {"pending", "running", "retry_wait"}]
        deferred = next(
            (job for job in reversed(active_jobs) if job.get("error_class") == "ProviderRuntimeNotConfiguredDeferred"),
            None,
        )
        latest_job = max(
            intelligence_jobs,
            key=lambda job: (int(job.get("updated_at_ms") or 0), str(job.get("id") or "")),
            default=None,
        )
        # A later lexical-gate skip must not erase a real provider failure (or
        # a successful Pi decision) from the user-facing coach status.
        coach_jobs = [
            job
            for job in intelligence_jobs
            if (job.get("request_context") or {}).get("task_mode") != "discussion_state"
        ]
        latest_coach_job = max(
            (
                job
                for job in coach_jobs
                if str(((job.get("output") or {}).get("coach") or {}).get("status") or "")
                not in {"", "not_triggered", "suppressed"}
            ),
            key=lambda job: (int(job.get("updated_at_ms") or 0), str(job.get("id") or "")),
            default=max(
                coach_jobs, key=lambda job: (int(job.get("updated_at_ms") or 0), str(job.get("id") or "")), default=None
            ),
        )
        return active_jobs, deferred, latest_job, latest_coach_job

    def _project_intelligence_runtime(self, projected, deferred, active_jobs, latest_job):
        provider_config = llm_service.LlmConfig.from_env()
        runtime = dict(projected.get("runtime") or {})
        if provider_config is None or deferred is not None:
            runtime["ai"] = {
                "state": "paused",
                "label": "AI 未连接",
                "level": None,
                "detail": "本地实时提示可用；连接模型后恢复 Pi 和语义理解",
                "error_class": "ProviderRuntimeNotConfiguredDeferred",
            }
        elif active_jobs:
            runtime["ai"] = {"state": "busy", "label": "AI 正在理解", "level": None, "detail": None}
        elif latest_job is not None and latest_job.get("status") == "failed":
            runtime["ai"] = {
                "state": "paused",
                "label": "实时理解待重试",
                "level": None,
                "detail": "模型仍已连接，本轮实时理解失败，不影响录音和会后整理",
                "error_class": latest_job.get("error_class"),
            }
        else:
            runtime["ai"] = {"state": "active", "label": "AI 已连接", "level": None, "detail": None}
        return provider_config, runtime

    def _project_coach_policy(self, projected, meeting_id, provider_config):
        review = dict(projected.get("review") or {})
        preparation = (
            self.meeting_preparation_store.get(meeting_id) if self.meeting_preparation_store is not None else None
        )
        coach_enabled = self._realtime_coach_enabled()
        coach_policy_enabled = (
            coach_enabled
            and (
                preparation.proactive_suggestion_policy
                if preparation is not None
                else self.v2_persistence.get_coach_input_context(meeting_id)["user_memory"]["preferences"].get(
                    "suggestion_policy", "low_frequency"
                )
            )
            != "off"
        )
        if not coach_policy_enabled:
            if not coach_enabled or (projected.get("coach_decision") or {}).get("trigger_type") != "user_request":
                projected["follow_up"] = None
                projected["coach_intervention"] = None
                projected["coach_decision"] = None
            if coach_enabled:
                projected["coach_history"] = [
                    entry
                    for entry in projected.get("coach_history") or []
                    if (entry.get("coach_decision") or entry).get("trigger_type") == "user_request"
                ]
        provider_circuit = (
            self.realtime_provider_circuit.snapshot(_realtime_provider_identity(provider_config))
            if provider_config is not None
            else None
        )
        realtime_provider_available = provider_config is not None and (
            provider_circuit is None or provider_circuit.state == "closed"
        )
        return review, coach_enabled, coach_policy_enabled, provider_circuit, realtime_provider_available

    def _project_ai_runtime_capabilities(
        self, runtime, realtime_provider_available, provider_config, provider_circuit, transcript_capability,
        coach_policy_enabled, coach_enabled, active_jobs, projected, latest_coach_job, review,
    ):
        runtime["ai"]["capabilities"] = {
            "provider": {
                "state": "active" if realtime_provider_available else "paused" if provider_config is not None else "offline",
                "label": (
                    "模型已连接"
                    if realtime_provider_available
                    else "实时 Provider 暂不可用"
                    if provider_config is not None
                    else "模型未连接"
                ),
                "detail": (
                    provider_config.model
                    if realtime_provider_available
                    else f"已连续失败 {provider_circuit.failure_count} 次，最近原因：{provider_circuit.last_failure_class or '未知'}"
                    if provider_circuit is not None
                    else None
                ),
                "error_class": provider_circuit.reason if provider_circuit is not None and not realtime_provider_available else None,
            },
            "transcript": transcript_capability,
            "intelligence": {
                "state": runtime["ai"]["state"],
                "label": runtime["ai"]["label"],
                "error_class": runtime["ai"].get("error_class"),
            },
            "proactive_suggestions": _coach_runtime_capability(
                enabled=coach_policy_enabled,
                disabled_reason="disabled_by_meeting_policy" if coach_enabled and not coach_policy_enabled else "disabled_by_setting" if not coach_enabled else None,
                provider_configured=provider_config is not None,
                active=any((job.get("request_context") or {}).get("task_mode") != "discussion_state" for job in active_jobs),
                capture_active=(projected.get("audio") or {}).get("status") == "recording",
                requested_runtime=configured_coach_runtime(),
                latest_job=latest_coach_job,
            ),
            "review": {
                "state": "error" if review.get("status") == "failed" else "busy" if review.get("status") == "processing" else "idle",
                "label": (
                    "会后整理失败" if review.get("status") == "failed"
                    else "会后整理中" if review.get("status") == "processing"
                    else "会后整理待核对" if review.get("status") == "degraded"
                    else "会后整理就绪" if review.get("status") == "ready"
                    else "会后整理待开始"
                ),
            },
        }

    def _decorate_formal_snapshot_runtime(
        self,
        meeting_id,
        projected,
        transcript_capability,
        coach_runtime_history,
    ):
        active_jobs, deferred, latest_job, latest_coach_job = self._snapshot_intelligence_jobs(meeting_id)
        provider_config, runtime = self._project_intelligence_runtime(
            projected,
            deferred,
            active_jobs,
            latest_job,
        )
        review, coach_enabled, coach_policy_enabled, provider_circuit, realtime_provider_available = (
            self._project_coach_policy(
                projected,
                meeting_id,
                provider_config,
            )
        )
        self._project_ai_runtime_capabilities(
            runtime,
            realtime_provider_available,
            provider_config,
            provider_circuit,
            transcript_capability,
            coach_policy_enabled,
            coach_enabled,
            active_jobs,
            projected,
            latest_coach_job,
            review,
        )
        if self._live_analysis_profile(meeting_id) == "participation":
            runtime["ai"]["capabilities"]["discussion_state"] = self.v2_persistence.get_discussion_state_capability(
                meeting_id
            )
        projected["runtime"] = runtime
        projected = _clear_ended_coach_projection(projected)
        diagnostics = dict(projected.get("diagnostics") or {})
        diagnostics["formal_ai_projection"] = "llm_first_with_strict_local_reflex"
        diagnostics["coach_runtime_history"] = coach_runtime_history
        projected["diagnostics"] = diagnostics
        return projected
