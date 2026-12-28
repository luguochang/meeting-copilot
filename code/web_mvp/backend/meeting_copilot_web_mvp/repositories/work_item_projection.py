from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from .constants import AGENT_WORK_ITEM_EVIDENCE_RELATIONS
from .errors import IntelligenceProjectionError
from .intelligence_context import _eligible_coach_candidate_events, _timing_ms
from .projection_utils import _json_dump, _stable_id
from .validation import _required


class WorkItemProjectionMixin:

    def _upsert_agent_work_item_locked(
        self,
        *,
        meeting_id: str,
        job_id: str,
        decision: Mapping[str, Any],
        intervention: Mapping[str, Any] | None,
        now_ms: int,
        current_seq: int,
        fallback_segment_id: str | None = None,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Persist the business item behind one coach decision.

        Coach events are an append-only audit trail, but workers need a small
        queryable projection that survives a process restart. This method is
        intentionally called inside the intelligence projection transaction so
        an item and its formal decision can never diverge.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        if not isinstance(decision, Mapping):
            raise IntelligenceProjectionError("agent work item requires a coach decision")
        now_ms = max(0, int(now_ms))
        current_seq = max(0, int(current_seq))
        self._raise_if_tombstoned_locked(meeting_id)

        decision_id = str(decision.get("decision_id") or "").strip() or None
        job = self._conn.execute("SELECT request_context_json FROM jobs WHERE id=? AND meeting_id=?", (job_id, meeting_id)).fetchone()
        metadata = json.loads(job["request_context_json"] or "{}") if job is not None else {}
        if metadata.get("profile") == "participation":
            return self._complete_discussion_locked(meeting_id=meeting_id, job_id=job_id, metadata=metadata,
                                                    decision=decision, intervention=intervention,
                                                    now_ms=now_ms, current_seq=current_seq)
        return self._publish_coach_work_item_locked(
            decision, job_id, meeting_id, expected_version, fallback_segment_id, intervention, now_ms, decision_id,
            current_seq,
        )

    def _work_item_lineage(self, decision, job_id):
        lifecycle_refresh = bool(decision.get("lifecycle_refresh"))
        previous_decision_id = (
            str(decision.get("lifecycle_refresh_previous_decision_id") or "").strip()
            if lifecycle_refresh
            else ""
        )
        candidates = _eligible_coach_candidate_events(decision)
        candidate_key = str(decision.get("candidate_key") or "").strip()
        if not candidate_key and candidates:
            candidate_key = str(candidates[0].get("candidate_key") or "").strip()
        if not candidate_key:
            candidate_key = str(decision.get("candidate_event") or "").strip()
        if not candidate_key:
            candidate_key = f"job:{job_id}"
        return lifecycle_refresh, previous_decision_id, candidates, candidate_key

    def _find_versioned_work_item_locked(self, previous_decision_id, meeting_id, candidate_key, expected_version):
        existing: sqlite3.Row | None = None
        if previous_decision_id:
            existing = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE meeting_id = ? "
                "AND latest_decision_id = ? ORDER BY updated_at_ms DESC LIMIT 1",
                (meeting_id, previous_decision_id),
            ).fetchone()
        if existing is None:
            existing = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE meeting_id = ? AND dedupe_key = ?",
                (meeting_id, candidate_key),
            ).fetchone()
        if expected_version is not None and (
            existing is None or int(existing["version"]) != int(expected_version)
        ):
            raise RuntimeError("agent work item version conflict")
        return existing

    def _collect_work_item_evidence_locked(self, fallback_segment_id, meeting_id, intervention, candidates):
        evidence_specs: list[dict[str, Any]] = []
        seen_evidence: set[tuple[str, int, str]] = set()

        def add_evidence(raw_ids: Any, *, relation: str, quote: Any) -> None:
            if relation not in AGENT_WORK_ITEM_EVIDENCE_RELATIONS:
                raise IntelligenceProjectionError("unsupported agent work item evidence relation")
            ids = raw_ids if isinstance(raw_ids, list) else []
            if not ids and fallback_segment_id:
                ids = [fallback_segment_id]
            for raw_id in ids[:16]:
                segment_id = str(raw_id or "").strip()
                if not segment_id:
                    continue
                segment = self._conn.execute(
                    "SELECT segment_id, revision, text, normalized_text FROM transcript_segments "
                    "WHERE meeting_id = ? AND segment_id = ?",
                    (meeting_id, segment_id),
                ).fetchone()
                if segment is None:
                    raise IntelligenceProjectionError(
                        f"agent work item evidence is outside the meeting: {segment_id}"
                    )
                normalized_quote = " ".join(str(quote or "").split())[:4_000]
                if not normalized_quote:
                    normalized_quote = " ".join(
                        str(segment["normalized_text"] or segment["text"] or "").split()
                    )[:4_000]
                key = (segment_id, int(segment["revision"]), relation)
                if key in seen_evidence:
                    continue
                seen_evidence.add(key)
                evidence_specs.append(
                    {
                        "segment_id": segment_id,
                        "revision": int(segment["revision"]),
                        "relation": relation,
                        "quote": normalized_quote,
                    }
                )

        intervention_ids = intervention.get("evidence_segment_ids") if isinstance(intervention, Mapping) else None
        intervention_quote = (
            intervention.get("evidence_quote") if isinstance(intervention, Mapping) else None
        )
        if intervention_ids:
            add_evidence(intervention_ids, relation="supporting", quote=intervention_quote)
        for candidate in candidates:
            add_evidence(
                candidate.get("evidence_segment_ids"),
                relation="trigger",
                quote=intervention_quote or candidate.get("reason"),
            )
        if not evidence_specs:
            add_evidence([], relation="trigger", quote=intervention_quote)
        evidence_ids = list(dict.fromkeys(item["segment_id"] for item in evidence_specs))
        return evidence_specs, evidence_ids

    def _work_item_state(self, decision, lifecycle_refresh, previous_decision_id, intervention, existing):
        status = str(decision.get("status") or "").strip().lower()
        resolution = lifecycle_refresh and bool(previous_decision_id)
        if resolution:
            state = "resolved"
        elif isinstance(intervention, Mapping) and status == "intervention":
            state = "ready"
        elif status in {"timed_out", "failed", "protected_silent"}:
            state = "waiting_for_evidence"
        else:
            state = "investigating"
        if existing is not None and str(existing["state"]) in {"dismissed", "expired"} and not resolution:
            state = str(existing["state"])
        return status, resolution, state

    def _work_item_description(self, intervention, candidates, decision):
        title = ""
        summary = ""
        if isinstance(intervention, Mapping):
            title = str(intervention.get("title") or intervention.get("event_type") or "").strip()
            summary = str(
                intervention.get("why_now") or intervention.get("reason") or intervention.get("recommendation") or ""
            ).strip()
        if not title and candidates:
            title = str(candidates[0].get("event_type") or candidates[0].get("candidate_key") or "未闭环事项")
        if not summary:
            summary = str(decision.get("decision_reason") or decision.get("status_reason") or "").strip()
        title = title[:200] or "未闭环事项"
        summary = summary[:4_000] or title
        trigger_type = str(decision.get("trigger_type") or "").strip()
        if not trigger_type and candidates:
            trigger_type = str(candidates[0].get("trigger_type") or "").strip()
        trigger_type = trigger_type or "delta"
        priority = 0
        for candidate in candidates:
            try:
                priority = max(priority, int(candidate.get("candidate_priority") or 0))
            except (TypeError, ValueError, OverflowError):
                continue
        needed_raw = decision.get("needed") or decision.get("needed_fields")
        if needed_raw is None and isinstance(intervention, Mapping):
            needed_raw = intervention.get("needed") or intervention.get("needed_fields")
        needed = [str(item).strip()[:200] for item in (needed_raw if isinstance(needed_raw, list) else []) if str(item).strip()][:32]
        return title, summary, trigger_type, priority, needed

    def _work_item_execution_outcome(self, intervention, decision, resolution, status):
        valid_until = _timing_ms(
            (intervention or {}).get("valid_until_ms") if isinstance(intervention, Mapping) else decision.get("valid_until_ms")
        )
        execution_status = (
            "resolved"
            if resolution
            else "succeeded"
            if isinstance(intervention, Mapping) and status == "intervention"
            else "failed"
            if decision.get("fallback_error_code") or status in {"timed_out", "failed"}
            else status or "unknown"
        )
        failure_reason = None if execution_status in {"succeeded", "resolved"} else str(
            decision.get("fallback_error_code") or decision.get("status_reason") or ""
        ).strip() or None
        return valid_until, execution_status, failure_reason

    def _write_work_item_locked(self, existing, work_item_id, meeting_id, candidate_key, values):
        if existing is None:
            self._conn.execute(
                "INSERT INTO agent_work_items (work_item_id, meeting_id, dedupe_key, kind, state, priority, "
                "title, summary, trigger_type, trigger_job_id, latest_decision_id, latest_run_id, evidence_json, "
                "evidence_segment_ids_json, needed_json, last_checked_seq, next_check_at_ms, last_execution_status, "
                "failure_reason, version, created_at_ms, updated_at_ms, resolved_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (work_item_id, meeting_id, candidate_key, "commitment", *values[1:]),
            )
        else:
            self._conn.execute(
                "UPDATE agent_work_items SET dedupe_key = ?, state = ?, priority = ?, title = ?, summary = ?, "
                "trigger_type = ?, trigger_job_id = ?, latest_decision_id = ?, latest_run_id = ?, evidence_json = ?, "
                "evidence_segment_ids_json = ?, needed_json = ?, last_checked_seq = ?, next_check_at_ms = ?, "
                "last_execution_status = ?, failure_reason = ?, version = ?, updated_at_ms = ?, resolved_at_ms = ? "
                "WHERE work_item_id = ? AND meeting_id = ?",
                (*values[:17], values[18], values[19], work_item_id, meeting_id),
            )

    def _store_work_item_evidence_locked(self, evidence_specs, work_item_id, meeting_id, now_ms):
        for evidence in evidence_specs:
            self._conn.execute(
                "INSERT OR IGNORE INTO agent_work_item_evidence (work_item_id, meeting_id, segment_id, revision, relation, quote, observed_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    work_item_id,
                    meeting_id,
                    evidence["segment_id"],
                    evidence["revision"],
                    evidence["relation"],
                    evidence["quote"],
                    now_ms,
                ),
            )
        row = self._conn.execute(
            "SELECT * FROM agent_work_items WHERE work_item_id = ? AND meeting_id = ?",
            (work_item_id, meeting_id),
        ).fetchone()
        evidence_rows = self._conn.execute(
            "SELECT * FROM agent_work_item_evidence WHERE work_item_id = ? ORDER BY observed_at_ms, segment_id, revision",
            (work_item_id,),
        ).fetchall()
        return self._agent_work_item_dict(row, evidence_rows=evidence_rows)

    def _publish_coach_work_item_locked(
        self, decision, job_id, meeting_id, expected_version, fallback_segment_id, intervention, now_ms,
        decision_id, current_seq,
    ):
        lifecycle_refresh, previous_decision_id, candidates, candidate_key = self._work_item_lineage(decision, job_id)

        existing = self._find_versioned_work_item_locked(
            previous_decision_id, meeting_id, candidate_key, expected_version,
        )

        evidence_specs, evidence_ids = self._collect_work_item_evidence_locked(
            fallback_segment_id, meeting_id, intervention, candidates,
        )

        status, resolution, state = self._work_item_state(
            decision, lifecycle_refresh, previous_decision_id, intervention, existing,
        )

        title, summary, trigger_type, priority, needed = self._work_item_description(
            intervention, candidates, decision,
        )
        valid_until, execution_status, failure_reason = self._work_item_execution_outcome(
            intervention, decision, resolution, status,
        )
        work_item_id = str(existing["work_item_id"]) if existing is not None else _stable_id(
            "work-item", meeting_id, candidate_key
        )
        version = int(existing["version"]) + 1 if existing is not None else 1
        resolved_at_ms = now_ms if resolution else (None if state != "resolved" else existing["resolved_at_ms"] if existing else now_ms)
        values = (
            candidate_key,
            state,
            priority,
            title,
            summary,
            trigger_type,
            job_id,
            decision_id,
            str(decision.get("run_id") or "").strip() or None,
            _json_dump(evidence_specs),
            _json_dump(evidence_ids),
            _json_dump(needed),
            current_seq,
            valid_until,
            execution_status,
            failure_reason,
            version,
            now_ms,
            now_ms,
            resolved_at_ms,
        )
        self._write_work_item_locked(existing, work_item_id, meeting_id, candidate_key, values)
        return self._store_work_item_evidence_locked(evidence_specs, work_item_id, meeting_id, now_ms)
