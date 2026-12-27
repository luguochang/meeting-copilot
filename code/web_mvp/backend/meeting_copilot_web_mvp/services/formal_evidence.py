from __future__ import annotations

import time
from typing import Any, Mapping

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.coach_ui_render_receipt import current_publication_receipt

from .app_constants import (
    FORMAL_REALTIME_AI_EVENT_TYPES,
    FORMAL_REALTIME_AI_PROJECTION_KEYS,
    LOCAL_REFLEX_COACH_EVENT_TYPES,
)
from .provider_policy import _valid_host_coach_source_retraction


class FormalEvidenceMixin:
    def _valid_llm_first_event_context(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        required_text_fields = ("job_id", "batch_id", "provider", "model")
        if value.get("source") != "llm_first" or value.get("llm_called") is not True:
            return None
        if any(not str(value.get(field) or "").strip() for field in required_text_fields):
            return None
        evidence = value.get("evidence")
        if not isinstance(evidence, dict) or not isinstance(evidence.get("segment_ids"), list):
            return None
        if not any(str(item).strip() for item in evidence["segment_ids"]):
            return None
        return dict(value)

    def _valid_local_reflex_event_payload(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if (
            value.get("source") != "local_reflex"
            or value.get("llm_called") is not False
            or value.get("llm_call_status") != "not_called"
            or value.get("runtime_used") != "local_reflex"
            or value.get("pi_provider_attempted") is not False
        ):
            return None
        decision = value.get("coach_decision")
        intervention = value.get("coach_intervention")
        evidence = value.get("evidence")
        if (
            not isinstance(decision, dict)
            or not isinstance(intervention, dict)
            or not isinstance(evidence, dict)
            or decision.get("origin") != "local_reflex"
            or intervention.get("origin") != "local_reflex"
            or decision.get("status") != "intervention"
        ):
            return None
        local_reflex_kind = str(
            intervention.get("local_reflex_kind") or decision.get("local_reflex_kind") or ""
        ).strip()
        if decision.get("local_reflex_kind") != local_reflex_kind or LOCAL_REFLEX_COACH_EVENT_TYPES.get(
            local_reflex_kind
        ) != intervention.get("event_type"):
            return None
        evidence_ids = evidence.get("segment_ids")
        if (
            not isinstance(evidence_ids, list)
            or not any(str(item).strip() for item in evidence_ids)
            or not str(evidence.get("quote") or "").strip()
        ):
            return None
        return dict(value)

    def _llm_first_event_context_for_job(self, job_id: str) -> dict[str, Any] | None:
        normalized_job_id = str(job_id or "").strip()
        if not normalized_job_id:
            return None
        cached = self._valid_llm_first_event_context(self.app.state.llm_first_event_contexts.get(normalized_job_id))
        if cached is not None:
            return cached
        if self.v2_persistence is None:
            return None
        try:
            job = self.v2_persistence.get_job(normalized_job_id)
        except KeyError:
            return None
        output = job.get("output") if isinstance(job, dict) else None
        context = self._valid_llm_first_event_context(
            output.get("formal_event_context") if isinstance(output, dict) else None
        )
        if context is not None:
            self.app.state.llm_first_event_contexts[normalized_job_id] = context
        return context

    def _evidence_from_value(self, value: Any, fallback: dict[str, Any]) -> dict[str, Any]:
        source = value if isinstance(value, dict) else {}
        raw_ids = source.get("segment_ids") or source.get("evidence_segment_ids") or []
        segment_ids = [str(item).strip() for item in raw_ids if str(item).strip()]
        if not segment_ids:
            segment_ids = [str(item).strip() for item in fallback.get("segment_ids") or [] if str(item).strip()]
        evidence = {
            "segment_ids": segment_ids,
            "quote": str(source.get("quote") or source.get("evidence_quote") or fallback.get("quote") or "").strip(),
        }
        for key in ("evidence_hash", "state_revision"):
            if source.get(key) is not None:
                evidence[key] = source[key]
            elif fallback.get(key) is not None:
                evidence[key] = fallback[key]
        return evidence

    def _formal_event_evidence(self, event: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        fallback = dict(context.get("evidence") or {})
        event_type = str(event.get("type") or "")
        if event_type == "meeting.topic.updated":
            return self._evidence_from_value(context.get("topic_evidence"), fallback)
        if event_type == "meeting.intelligence.applied":
            coach_intervention = payload.get("coach_intervention")
            if isinstance(coach_intervention, dict):
                return self._evidence_from_value(coach_intervention, fallback)
            follow_up = payload.get("semantic_follow_up") or payload.get("follow_up")
            return self._evidence_from_value(
                context.get("follow_up_evidence") if isinstance(follow_up, dict) else None,
                fallback,
            )
        entity = payload.get("entity")
        if isinstance(entity, dict):
            entity_evidence = entity.get("evidence") if isinstance(entity.get("evidence"), dict) else {}
            return self._evidence_from_value(
                {
                    "segment_ids": entity.get("evidence_segment_ids") or entity_evidence.get("segment_ids"),
                    "quote": payload.get("evidence_quote") or entity_evidence.get("quote"),
                },
                fallback,
            )
        return self._evidence_from_value(
            {
                "segment_ids": payload.get("evidence_segment_ids")
                or ([payload.get("evidence_segment_id")] if payload.get("evidence_segment_id") else []),
                "quote": payload.get("evidence_quote"),
            },
            fallback,
        )

    def _decorate_v2_formal_event(self, event: dict[str, Any]) -> dict[str, Any]:
        event_type = str(event.get("type") or "")
        if event_type not in FORMAL_REALTIME_AI_EVENT_TYPES:
            return event
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        payload = dict(payload)
        for card_key in ("coach_intervention", "coach_decision", "follow_up"):
            if isinstance(payload.get(card_key), Mapping):
                payload[card_key] = {
                    key: value for key, value in payload[card_key].items() if key != "ui_render_receipt"
                }
        payload.pop("ui_render_receipt", None)
        event = {**event, "payload": payload}
        if _valid_host_coach_source_retraction(event):
            return {
                **event,
                "payload": {
                    **payload,
                    "source": "host_input_invalidation",
                    "llm_called": False,
                    "llm_call_status": "not_called",
                },
            }
        if payload.get("source") != "llm_first":
            return event
        job_id = str(payload.get("job_id") or event.get("causation_id") or "").strip()
        context = self._llm_first_event_context_for_job(job_id)
        if context is None:
            return event
        enriched_payload = {
            **payload,
            "source": "llm_first",
            "job_id": context["job_id"],
            "batch_id": context["batch_id"],
            "provider": context["provider"],
            "model": context["model"],
            "llm_called": True,
            "llm_call_status": "called",
            "evidence": self._formal_event_evidence(event, context),
        }
        projection_key = FORMAL_REALTIME_AI_PROJECTION_KEYS.get(event_type)
        if projection_key and isinstance(payload.get("entity"), dict):
            enriched_payload[projection_key] = payload["entity"]
        if event_type == "meeting.intelligence.applied" and self.v2_persistence is not None:
            card = enriched_payload.get("coach_intervention")
            if isinstance(card, Mapping):
                receipt = current_publication_receipt(
                    self.v2_persistence,
                    meeting_id=str(event.get("meeting_id") or ""),
                    job_id=job_id,
                    decision_id=str(card.get("decision_id") or ""),
                    event_seq=int(event.get("seq") or 0),
                    now_ms=time.time_ns() // 1_000_000,
                )
                if receipt is not None:
                    for key in ("coach_intervention", "coach_decision", "follow_up"):
                        if isinstance(enriched_payload.get(key), Mapping):
                            enriched_payload[key] = {**enriched_payload[key], "ui_render_receipt": receipt}
        return {**event, "payload": enriched_payload}

    def _current_correction_availability(self) -> dict[str, Any]:
        if not self._current_settings()["asr"]["l2_correction_enabled"]:
            return {
                "scope": "correction",
                "state": "disabled",
                "status": "disabled",
                "message": "AI校对已关闭，识别原文已保存",
            }
        config = llm_service.LlmConfig.from_env()
        if config is None:
            return {
                "scope": "correction",
                "state": "unconfigured",
                "status": "unconfigured",
                "message": "AI校对尚未配置，识别原文已保存",
            }
        return self.correction_availability.snapshot(config).to_dict()
