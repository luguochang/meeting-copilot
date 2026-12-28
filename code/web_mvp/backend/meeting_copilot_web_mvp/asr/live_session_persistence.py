"""Store the current live session and merge concurrent transcript revisions."""
from __future__ import annotations

import time
from typing import Any

from meeting_copilot_web_mvp.asr_live_events import ASR_LIVE_SOURCE, ASR_LIVE_TRACE_KIND, build_asr_live_events
from meeting_copilot_web_mvp.asr_semantic_quality import (
    BLOCKER as ASR_SEMANTIC_QUALITY_BLOCKER,
    evaluate_semantic_quality,
)
from meeting_copilot_web_mvp.realtime_transcript_correction import POLICY_VERSION as REALTIME_CORRECTION_POLICY_VERSION

from .capture import _source_qualified_streaming_events
from .constants import (
    LIVE_PROJECTION_MAX_EXTERNAL_REVISIONS,
    LIVE_PROJECTION_MAX_FINALS,
    LIVE_PROJECTION_MAX_PARTIALS,
    _log,
)
from .helpers import _bound_streaming_projection_events, _compact_cumulative_source_snapshots


class LiveSessionPersistenceMixin:
    def _upsert_live_session(
        self,
        streaming_events: list[dict[str, Any]], degradation_reasons: list[str]
    ) -> list[dict[str, Any]]:
        if self.asr_live_repo is None:
            return []
        bounded_streaming_events, dropped_streaming_events = _bound_streaming_projection_events(streaming_events)
        projection_streaming_events = _source_qualified_streaming_events(
            bounded_streaming_events,
            audio_source=self.audio_source,
        )
        semantic_quality = self._semantic_quality_for_streaming_events(projection_streaming_events)
        effective_degradation_reasons = list(degradation_reasons)
        if semantic_quality.get("blocker") == ASR_SEMANTIC_QUALITY_BLOCKER:
            effective_degradation_reasons.append(ASR_SEMANTIC_QUALITY_BLOCKER)
        live_events = self._build_live_transcript_events(projection_streaming_events)
        base_record = self._live_session_record(
            live_events, semantic_quality, effective_degradation_reasons, dropped_streaming_events
        )
        try:
            self.asr_live_repo.get(self.session_id)
        except KeyError:
            self.asr_live_repo.create(base_record)
        else:

            def merge_latest(existing: dict[str, Any]) -> dict[str, Any]:
                return self._merge_live_session_record(existing, live_events, base_record)

            self.asr_live_repo.update(self.session_id, merge_latest)
        _log.info(
            "asr.stream.persisted",
            session_id=self.session_id,
            finals=len(bounded_streaming_events),
            events=len(live_events),
            dropped_streaming_events=dropped_streaming_events,
        )
        return live_events

    def _build_live_transcript_events(self, projection_streaming_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        live_events = build_asr_live_events(
            session_id=self.session_id,
            provider=self.provider_metadata["provider"],
            streaming_events=projection_streaming_events,
            is_mock=self.provider_metadata["is_mock"],
        )
        source_segment_ids = {
            str(event.get("segment_id") or ""): str(event["source_segment_id"])
            for event in projection_streaming_events
            if event.get("segment_id") and event.get("source_segment_id")
        }
        for live_event in live_events:
            if live_event.get("event_type") not in {"transcript_partial", "transcript_final"}:
                continue
            payload = live_event.get("payload") or {}
            source_segment_id = source_segment_ids.get(str(payload.get("segment_id") or ""))
            if source_segment_id:
                payload["source_segment_id"] = source_segment_id
        return _compact_cumulative_source_snapshots(live_events)

    def _live_session_record(
        self,
        live_events: list[dict[str, Any]],
        semantic_quality: dict[str, Any],
        effective_degradation_reasons: list[str],
        dropped_streaming_events: int,
    ) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "provider": self.provider_metadata["provider"],
            "provider_mode": self.provider_metadata["provider_mode"],
            "is_mock": self.provider_metadata["is_mock"],
            "asr_fallback_used": self.provider_metadata["fallback_used"],
            "degradation_reasons": self._dedupe(effective_degradation_reasons),
            "asr_semantic_quality": semantic_quality,
            **(
                {"asr_runtime_profile": dict(self.provider_metadata["asr_runtime_profile"])}
                if self.provider_metadata.get("asr_runtime_profile")
                else {}
            ),
            "audio_source": self.audio_source,
            "input_source": self.audio_source,
            **({"audio": self.audio_asset} if self.audio_asset is not None else {}),
            "source": ASR_LIVE_SOURCE,
            "trace_kind": ASR_LIVE_TRACE_KIND,
            "settings_snapshot": {
                "asr": {"l3_normalize_enabled": bool(self.l3_normalize_enabled),
                        "correction_mode": self.selected_correction_mode},
                "scope": "websocket_connection_start",
            },
            **self.correction_mode_metadata(),
            **(
                {"transcript_backfill": dict(self.interrupted_backfill_state)}
                if self.interrupted_backfill_state
                else {}
            ),
            "live_projection": {
                "policy_version": "recent-canonical-window.v1",
                "complete_transcript_source": "v2_normalized_tables",
                "max_finals": LIVE_PROJECTION_MAX_FINALS,
                "max_partials": LIVE_PROJECTION_MAX_PARTIALS,
                "max_external_revisions": LIVE_PROJECTION_MAX_EXTERNAL_REVISIONS,
                "dropped_streaming_event_count": dropped_streaming_events,
                "dropped_external_revision_count": 0,
                "total_final_count": self.endpoint_final_count,
            },
            "events": live_events,
            "last_activity_at_epoch_ms": time.time_ns() // 1_000_000,
        }

    def _merge_live_session_record(
        self, existing: dict[str, Any], live_events: list[dict[str, Any]], base_record: dict[str, Any]
    ) -> dict[str, Any]:
        live_event_ids = {str(event.get("id") or "") for event in live_events}
        all_external_revisions = [
            event
            for event in list(existing.get("events") or [])
            if event.get("event_type") == "transcript_revision"
            and (event.get("payload") or {}).get("correction", {}).get("policy_version")
            == REALTIME_CORRECTION_POLICY_VERSION
            and str(event.get("id") or "") not in live_event_ids
        ]
        external_revisions = all_external_revisions[-LIVE_PROJECTION_MAX_EXTERNAL_REVISIONS:]
        merged_events = [*live_events, *external_revisions]
        for sequence, event in enumerate(merged_events, start=1):
            event["sequence"] = sequence
        retained_degradation_reasons = [
            reason
            for reason in list(existing.get("degradation_reasons") or [])
            if reason != ASR_SEMANTIC_QUALITY_BLOCKER
        ]
        return {
            **existing,
            **base_record,
            "degradation_reasons": self._dedupe(
                [
                    *retained_degradation_reasons,
                    *list(base_record.get("degradation_reasons") or []),
                ]
            ),
            "events": merged_events,
            "live_projection": {
                **dict(base_record["live_projection"]),
                "dropped_external_revision_count": max(
                    0,
                    len(all_external_revisions) - len(external_revisions),
                ),
            },
            "suggestion_cards": list(existing.get("suggestion_cards") or []),
            "approach_cards": list(existing.get("approach_cards") or []),
            "minutes": dict(existing.get("minutes") or {}),
            "auto_suggestion": dict(existing.get("auto_suggestion") or {}),
            "realtime_transcript_correction": dict(existing.get("realtime_transcript_correction") or {}),
        }

    def _unsent_realtime_candidate_events(self, live_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        outgoing: list[dict[str, Any]] = []
        for event in live_events:
            if event.get("event_type") != "suggestion_candidate_event":
                continue
            event_id = str(event.get("id") or "")
            if not event_id:
                continue
            if event_id in self.sent_live_candidate_event_ids:
                continue
            self.sent_live_candidate_event_ids.add(event_id)
            outgoing.append(event)
        return outgoing

    def _semantic_quality_for_streaming_events(self, streaming_events: list[dict[str, Any]]) -> dict[str, Any]:
        transcript = " ".join(
            str(event.get("text") or "").strip()
            for event in streaming_events
            if event.get("event_type") == "final" and str(event.get("text") or "").strip()
        ).strip()
        if not transcript:
            return {
                "schema_version": "asr_semantic_quality.v1",
                "policy_version": "general_chinese_technical_meeting.v3",
                "status": "not_evaluated",
                "blocker": None,
                "matched_entities": [],
                "matched_entity_groups": [],
                "missing_entity_groups": [],
                "technical_entity_hit_count": 0,
                "technical_group_hit_count": 0,
                "gibberish_score": 0.0,
                "latin_token_count": 0,
                "unknown_latin_token_count": 0,
                "unknown_latin_tokens": [],
                "mixed_language_fragmentation_score": 0.0,
                "quality_failure_reasons": [],
                "reason": "transcript_empty",
            }
        return evaluate_semantic_quality(transcript)

    def _dedupe(self, values: list[str]) -> list[str]:
        deduped: list[str] = []
        for value in values:
            if value not in deduped:
                deduped.append(value)
        return deduped
