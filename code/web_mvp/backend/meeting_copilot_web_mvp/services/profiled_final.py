from __future__ import annotations

import time
import uuid
from dataclasses import replace
from typing import Any

from meeting_copilot_web_mvp.realtime_answer_copilot import (
    AnswerTrigger,
    automatic_answer_policy_gate,
    detect_answer_trigger,
    detect_discussion_trigger,
    is_low_information_question_tail,
)
from meeting_copilot_web_mvp.v2_persistence import transcript_evidence_hash

from .app_constants import _log


class ProfiledFinalMixin:
    def _commit_v2_final_with_profile(self, session_id: str, event: dict[str, Any]) -> dict[str, Any] | None:
        if self.v2_persistence is None:
            return None
        speech_endpoint_at_ns = time.monotonic_ns()
        raw_segment_id = str(event.get("segment_id") or "").strip()
        text = str(event.get("text") or "").strip()
        if not raw_segment_id or not text:
            raise ValueError("V2 final commit requires segment_id and text")
        source_track, segment_id = self._profiled_final_identity(event, raw_segment_id)
        normalized_text = str(event.get("normalized_text") or text).strip()
        copilot = source_track != "uploaded_file" and self.copilot_v2.running
        if copilot:
            participation_profile = True  # Keep correction, suppress legacy answer and intelligence jobs.
            timeline_offset_ms = max(0, int(event.get("timeline_offset_ms") or 0))
            answer_trigger = AnswerTrigger(False, None, "copilot_v2", 1.0)
        else:
            participation_profile, timeline_offset_ms, answer_trigger = self._profiled_answer_trigger(
                session_id, source_track, event, normalized_text,
            )
        evidence_hash = transcript_evidence_hash(segment_id, normalized_text)
        if participation_profile and not copilot:
            answer_trigger = replace(answer_trigger, should_answer=False, reason="participation_profile")
        realtime_reservation_id = self._reserve_final_intelligence_lane(participation_profile)
        # Publish real post-commit observations before a polling worker
        # can enter its handler. The durable claim remains independent.
        with self.pipeline_traces.publication_guard():
            committed, trace_at_ns = self._commit_reserved_final(
                session_id,
                segment_id,
                text,
                normalized_text,
                timeline_offset_ms,
                event,
                evidence_hash,
                source_track,
                answer_trigger,
                participation_profile,
                realtime_reservation_id,
            )
            self._bind_committed_intelligence_reservation(
                committed,
                realtime_reservation_id,
                session_id,
                segment_id,
            )
            self._trace_committed_final_jobs(
                committed,
                session_id,
                segment_id,
                trace_at_ns,
                speech_endpoint_at_ns,
                source_track,
            )
        if copilot and committed["created"] and not committed["source_duplicate"]:
            self.copilot_v2.on_final(session_id)
        self._wake_profiled_final_jobs(committed, answer_trigger, session_id)
        return committed

    def _profiled_final_identity(self, event, raw_segment_id):
        source_track = self._transcript_source_track(
            event.get("source_track") or event.get("audio_source") or event.get("input_source")
        )
        use_source_namespace = bool(
            event.get(
                "use_source_segment_namespace",
                source_track in {"microphone", "system_audio"},
            )
        )
        capture_epoch = max(0, int(event.get("capture_epoch") or 0))
        namespace_prefix = (
            f"{source_track}:e{capture_epoch}:"
            if source_track in {"microphone", "system_audio"} and capture_epoch > 0
            else f"{source_track}:"
        )
        segment_id = (
            f"{namespace_prefix}{raw_segment_id}"
            if use_source_namespace
            and source_track in {"microphone", "system_audio"}
            and not raw_segment_id.startswith(namespace_prefix)
            else raw_segment_id
        )
        return source_track, segment_id

    def _suppress_duplicate_question_tail(
        self,
        answer_trigger,
        normalized_text,
        timeline_offset_ms,
        event,
        session_id,
        source_track,
    ):
        if answer_trigger.should_answer and is_low_information_question_tail(normalized_text):
            current_started_at_ms = timeline_offset_ms + int(event.get("start_ms") or 0)
            prior_segments = [
                item
                for item in self.v2_persistence.get_snapshot(
                    session_id,
                    segment_limit=32,
                ).get("segments")
                or []
                if str(item.get("source_track") or "") == str(source_track or "")
                and int(item.get("ended_at_ms") or 0) <= current_started_at_ms
            ]
            prior_segment = prior_segments[-1] if prior_segments else None
            prior_segment_id = str((prior_segment or {}).get("segment_id") or "").strip()
            prior_ended_at_ms = int((prior_segment or {}).get("ended_at_ms") or 0)
            prior_answer_exists = bool(
                prior_segment_id
                and any(
                    str(candidate.get("evidence_segment_id") or "") == prior_segment_id
                    for candidate in self.v2_persistence.list_jobs(
                        meeting_id=session_id,
                        lane="answer",
                    )
                )
            )
            if prior_answer_exists and 0 <= current_started_at_ms - prior_ended_at_ms <= 3_000:
                answer_trigger = replace(
                    answer_trigger,
                    should_answer=False,
                    question_text=None,
                    reason="low_information_tail_preserved_previous_answer",
                    confidence=0.99,
                )
        return answer_trigger

    def _select_discussion_answer_policy(
        self,
        answer_trigger,
        session_id,
        normalized_text,
        timeline_offset_ms,
        event,
        preparation,
        proactive_policy,
    ):
        if answer_trigger.reason == "no_question_boundary":
            recent_segments = self.v2_persistence.get_snapshot(session_id, segment_limit=100).get("segments") or []
            next_seq = max((int(item.get("transcript_seq") or 0) for item in recent_segments), default=0) + 1
            answer_trigger = detect_discussion_trigger(
                segments=[
                    *recent_segments,
                    {
                        "text": normalized_text,
                        "transcript_seq": next_seq,
                        "started_at_ms": timeline_offset_ms + int(event.get("start_ms") or 0),
                        "ended_at_ms": timeline_offset_ms
                        + int(event.get("end_ms") or event.get("received_at_ms") or 0),
                    },
                ],
                answer_jobs=self.v2_persistence.list_jobs(meeting_id=session_id, lane="answer"),
                meeting_goal=preparation.meeting_goal if preparation is not None else None,
                proactive_policy=proactive_policy,
            )
        answer_trigger = automatic_answer_policy_gate(
            answer_trigger,
            proactive_policy=proactive_policy,
            meeting_goal=preparation.meeting_goal if preparation is not None else None,
        )
        return answer_trigger

    def _profiled_answer_trigger(self, session_id, source_track, event, normalized_text):
        preparation = (
            self.meeting_preparation_store.get(session_id) if self.meeting_preparation_store is not None else None
        )
        participation_profile = self._live_analysis_profile(session_id) == "participation"
        single_track_mixed = bool(
            source_track == "microphone" and preparation is not None and preparation.input_source == "microphone"
        )
        proactive_policy = (
            preparation.proactive_suggestion_policy
            if preparation is not None
            else self.v2_persistence.get_coach_input_context(session_id)["user_memory"]["preferences"].get(
                "suggestion_policy", "low_frequency"
            )
        )
        timeline_offset_ms = max(0, int(event.get("timeline_offset_ms") or 0))
        answer_trigger = detect_answer_trigger(
            text=normalized_text,
            source_track=source_track,
            preset_id=preparation.preset_id if preparation is not None else "general",
            allow_single_track_microphone=single_track_mixed,
            single_track_focus_terms=(
                (*preparation.focus_points, *preparation.hotwords) if preparation is not None else ()
            ),
        )
        answer_trigger = self._suppress_duplicate_question_tail(
            answer_trigger,
            normalized_text,
            timeline_offset_ms,
            event,
            session_id,
            source_track,
        )
        answer_trigger = self._select_discussion_answer_policy(
            answer_trigger,
            session_id,
            normalized_text,
            timeline_offset_ms,
            event,
            preparation,
            proactive_policy,
        )
        return participation_profile, timeline_offset_ms, answer_trigger

    def _reserve_final_intelligence_lane(self, participation_profile):
        realtime_reservation_id = (
            f"intelligence-commit:{uuid.uuid4().hex}"
            if self.v2_persistence.semantic_projection_mode == "llm_first" and not participation_profile
            else None
        )
        if realtime_reservation_id is not None:
            # Reserve before the SQLite commit becomes visible so pending Pi
            # lifecycle state remains observable across the commit/claim gap.
            self.provider_lane_registry.reserve_unbound_realtime(realtime_reservation_id)
        return realtime_reservation_id

    def _commit_reserved_final(
        self,
        session_id,
        segment_id,
        text,
        normalized_text,
        timeline_offset_ms,
        event,
        evidence_hash,
        source_track,
        answer_trigger,
        participation_profile,
        realtime_reservation_id,
    ):
        try:
            committed = self.v2_persistence.commit_final_and_enqueue(
                meeting_id=session_id,
                final_id=f"final:{session_id}:{segment_id}",
                segment_id=segment_id,
                text=text,
                normalized_text=normalized_text,
                started_at_ms=timeline_offset_ms + int(event.get("start_ms") or 0),
                ended_at_ms=timeline_offset_ms + int(event.get("end_ms") or event.get("received_at_ms") or 0),
                evidence_hash=evidence_hash,
                now_ms=time.time_ns() // 1_000_000,
                speaker_id=(str(event["speaker_id"]) if event.get("speaker_id") is not None else None),
                speaker_confidence=event.get("speaker_confidence"),
                correlation_id=session_id,
                source_track=source_track,
                enqueue_answer=answer_trigger.should_answer,
                enqueue_intelligence=not participation_profile,
                answer_trigger_type="discussion" if answer_trigger.reason == "discussion" else "delta",
            )
            trace_at_ns = time.monotonic_ns()
        except BaseException:
            if realtime_reservation_id is not None:
                self.provider_lane_registry.release_realtime_reservation(realtime_reservation_id)
            raise
        return committed, trace_at_ns

    def _bind_committed_intelligence_reservation(
        self,
        committed,
        realtime_reservation_id,
        session_id,
        segment_id,
    ):
        intelligence_job_id = committed.get("job_ids", {}).get("intelligence")
        if realtime_reservation_id is not None:
            if intelligence_job_id is None:
                self.provider_lane_registry.release_realtime_reservation(realtime_reservation_id)
            else:
                self.provider_lane_registry.replace_realtime_reservation(
                    realtime_reservation_id,
                    str(intelligence_job_id),
                )
        _log.info(
            "meeting.v2.final_committed",
            session_id=session_id,
            segment_id=segment_id,
            event_seq=committed["event_seq"],
            created=committed["created"],
        )

    def _trace_committed_final_jobs(
        self,
        committed,
        session_id,
        segment_id,
        trace_at_ns,
        speech_endpoint_at_ns,
        source_track,
    ):
        if committed["created"]:
            for lane, job_id in committed["job_ids"].items():
                generation_id = (
                    f"suggestion:{session_id}:final:{session_id}:{segment_id}" if lane == "suggestion" else None
                )
                audio_active_ns = self.audio_active_marks.get(session_id)
                if audio_active_ns is not None:
                    self.pipeline_traces.observe(
                        job_id,
                        "audio_active",
                        meeting_id=session_id,
                        job_id=job_id,
                        generation_id=generation_id,
                        monotonic_ns=audio_active_ns,
                    )
                anchor = self.pipeline_traces.observe(
                    job_id,
                    "final_committed",
                    meeting_id=session_id,
                    job_id=job_id,
                    generation_id=generation_id,
                    monotonic_ns=trace_at_ns,
                    attributes={"segment_id": segment_id},
                )
                # Multiple tracks can coalesce into one intelligence job.
                # Its first committed segment owns both latency anchors and
                # the immutable source track. Corrections keep their own jobs.
                if anchor is None or anchor.attributes.get("segment_id") != segment_id:
                    continue
                self.pipeline_traces.record_provenance_stage(
                    job_id,
                    "speech_endpoint",
                    monotonic_ns=speech_endpoint_at_ns,
                    attributes={"source_track": source_track},
                )
                self.pipeline_traces.observe(
                    job_id,
                    "job_queued",
                    meeting_id=session_id,
                    job_id=job_id,
                    generation_id=generation_id,
                    monotonic_ns=trace_at_ns,
                    attributes={"lane": lane},
                )

    def _wake_profiled_final_jobs(self, committed, answer_trigger, session_id):
        if committed["created"]:
            executor = getattr(self.app.state, "v2_executor", None)
            if executor is not None:
                answer_job_id = committed["job_ids"].get("answer")
                if answer_job_id is not None and answer_trigger.should_answer:
                    self.v2_persistence.supersede_queued_answer_jobs(
                        meeting_id=session_id,
                        replacement_job_id=str(answer_job_id),
                        now_ms=time.time_ns() // 1_000_000,
                    )
                    executor.supersede_running(
                        "answer",
                        meeting_id=session_id,
                        replacement_job_id=str(answer_job_id),
                    )
                intelligence_job_id = committed["job_ids"].get("intelligence")
                if intelligence_job_id is not None:
                    executor.supersede_running(
                        "intelligence",
                        meeting_id=session_id,
                        replacement_job_id=str(intelligence_job_id),
                    )
                executor.wake()
