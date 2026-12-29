from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from fastapi import HTTPException, Request

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.knowledge_context import retrieve_meeting_knowledge

from .export_download import _v2_complete_transcript
from .pi_copilot_v2 import SHORTCUTS


class MeetingCoachMixin:
    def _ask_ai_evidence(self, meeting_id: str, payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        scope = str(payload.get("scope") or "recent").strip().lower()
        if scope not in {"selection", "recent", "chapter", "meeting", "project"}:
            raise HTTPException(status_code=422, detail="unsupported Ask AI scope")
        segments = [] if scope == "project" else _v2_complete_transcript(self._require_v2_persistence(), meeting_id)
        selected = self._select_ask_transcript_evidence(scope, payload, segments, meeting_id)
        bounded: list[dict[str, Any]] = []
        character_count = 0
        for segment in reversed(selected):
            text = str(segment.get("normalized_text") or segment.get("text") or "").strip()
            if not text:
                continue
            if bounded and character_count + len(text) > 24_000:
                break
            bounded.append(segment)
            character_count += len(text)
        bounded.reverse()
        evidence = [
            {
                "source_type": "transcript",
                "segment_id": str(segment.get("segment_id") or ""),
                "revision": int(segment.get("revision") or 1),
                "evidence_hash": str(segment.get("evidence_hash") or ""),
                "transcript_seq": int(segment.get("transcript_seq") or 0),
                "start_ms": segment.get("started_at_ms"),
                "end_ms": segment.get("ended_at_ms"),
                "quote": str(segment.get("normalized_text") or segment.get("text") or "").strip(),
            }
            for segment in bounded
        ]
        include_knowledge = payload.get("include_knowledge", True)
        if not isinstance(include_knowledge, bool):
            raise HTTPException(status_code=422, detail="include_knowledge must be boolean")
        if include_knowledge or scope == "project":
            knowledge = getattr(self.app.state, "knowledge_repository", None)
            if knowledge is not None:
                preparation = (
                    self.meeting_preparation_store.get(meeting_id)
                    if self.meeting_preparation_store is not None
                    else None
                )
                evidence.extend(
                    retrieve_meeting_knowledge(
                        knowledge,
                        meeting_id,
                        str(payload.get("question") or ""),
                        memory_scene=preparation.preset_id if preparation is not None else "general",
                        include_attachments=True,
                    )
                )
        if not evidence:
            raise HTTPException(
                status_code=409, detail="当前作用域没有可提问的文字或相关已确认资料，请选择项目资料或补充会议内容"
            )
        return scope, evidence

    def _select_ask_transcript_evidence(self, scope, payload, segments, meeting_id):
        selected: list[dict[str, Any]]
        if scope == "selection":
            raw_ids = payload.get("segment_ids") or []
            if not isinstance(raw_ids, list):
                raise HTTPException(status_code=422, detail="segment_ids must be an array")
            selected_ids = {str(value).strip() for value in raw_ids if str(value).strip()}
            selected = [segment for segment in segments if str(segment.get("segment_id") or "") in selected_ids]
        elif scope == "chapter":
            chapter_id = str(payload.get("chapter_id") or "").strip()
            chapters = self._require_v2_persistence().list_chapters(meeting_id)["chapters"]
            chapter = next((item for item in chapters if item["chapter_id"] == chapter_id), None)
            if chapter is None:
                raise HTTPException(status_code=422, detail="chapter_id is required for chapter scope")
            selected_ids = set(chapter["evidence_segment_ids"])
            selected = [segment for segment in segments if str(segment.get("segment_id") or "") in selected_ids]
        elif scope == "recent":
            try:
                recent_minutes = int(payload.get("recent_minutes") or 3)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="recent_minutes must be 1, 3, 5, or 10") from exc
            if recent_minutes not in {1, 3, 5, 10}:
                raise HTTPException(status_code=422, detail="recent_minutes must be 1, 3, 5, or 10")
            latest_end_ms = max(
                (int(segment.get("ended_at_ms") or segment.get("started_at_ms") or 0) for segment in segments),
                default=0,
            )
            selected = [
                segment
                for segment in segments
                if int(segment.get("ended_at_ms") or segment.get("started_at_ms") or 0)
                >= max(0, latest_end_ms - recent_minutes * 60_000)
            ]
        elif scope == "project":
            selected = []
        else:
            selected = segments
        return selected

    @staticmethod
    def _coach_idempotency_key(meeting_id, request):
        key = request.headers.get("idempotency-key", "").strip() or f"generated:{uuid.uuid4().hex}"
        return f"api.coach.request:{meeting_id}:{key}"

    def _require_copilot(self):
        if not self.copilot_v2.enabled:
            raise HTTPException(409, detail={
                "error": "pi_coach_disabled", "message": "请先在 AI 设置中配置远程模型并开启实时副驾。",
            })

    async def request_copilot_help(self, meeting_id: str, payload: dict[str, Any], request: Request):
        text = payload.get("request", payload.get("user_request"))
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            raise HTTPException(422, detail="请输入 1 至 500 字的副驾请求。")
        self._require_copilot()
        key = self._coach_idempotency_key(meeting_id, request)
        return await self.copilot_v2.manual(meeting_id, text.strip(), key)

    def patch_copilot_automatic(self, meeting_id: str, payload: dict[str, Any]):
        automatic = payload.get("automatic")
        if not isinstance(automatic, bool):
            raise HTTPException(422, detail="automatic must be boolean")
        self._require_copilot()
        store = self._require_meeting_preparation_store()
        with self.live_profile_guard:
            try:
                meeting = self._require_v2_persistence().get_meeting(meeting_id)
            except KeyError:
                raise HTTPException(404, detail="meeting not found") from None
            if meeting["state"] != "live":
                raise HTTPException(409, detail="meeting is not live")
            current = store.get(meeting_id)
            if automatic != self.copilot_v2.automatic_enabled(meeting_id):
                # A PATCH must not erase recording consent, the input device or locked ASR settings.
                fields = current.to_dict() if current else {
                    "meeting_id": meeting_id,
                    "correction_mode": self._meeting_correction_mode(meeting_id),
                    "live_analysis_profile": self._live_analysis_profile(meeting_id),
                }
                fields.pop("version", None)
                fields["proactive_suggestion_policy"] = "low_frequency" if automatic else "off"
                fields["updated_at_ms"] = time.time_ns() // 1_000_000
                store.save(**fields)
        return {"meeting_id": meeting_id, "automatic": automatic}

    async def request_v2_realtime_coach(
        self,
        meeting_id: str,
        payload: dict[str, Any],
        request: Request,
    ) -> dict[str, Any]:
        """Queue an explicit Pi coach request against the current live evidence."""

        if not self._realtime_coach_enabled():
            raise HTTPException(
                status_code=409,
                detail={"error": "pi_coach_disabled", "message": "Pi 教练已关闭，可在 AI 设置中开启。"},
            )
        user_request, intent, answer_id = self._parse_coach_request(payload)
        idempotency_key = self._coach_idempotency_key(meeting_id, request)
        topic_id, expected_basis_revision, selected_segment_ids = self._parse_coach_evidence_selection(
            payload,
        )
        if self.copilot_v2.enabled and user_request in SHORTCUTS:
            return await self.copilot_v2.manual(meeting_id, user_request, idempotency_key)
        try:
            config = llm_service.LlmConfig.from_env()
        except (TypeError, ValueError):
            config = None
        if config is None:
            raise HTTPException(status_code=409, detail="实时教练尚未连接模型 Provider")
        job = await self._submit_realtime_coach_request(
            intent,
            meeting_id,
            user_request,
            idempotency_key,
            answer_id,
            topic_id,
            expected_basis_revision,
            selected_segment_ids,
        )
        executor = getattr(self.app.state, "v2_executor", None)
        if executor is not None:
            for preempted_id in (job.get("request_context") or {}).get("preempted_job_ids") or []:
                executor.supersede_running(
                    "pi_deep", meeting_id=meeting_id, replacement_job_id=job["id"], expected_job_id=preempted_id
                )
                executor.supersede_running(
                    "discussion_state",
                    meeting_id=meeting_id,
                    replacement_job_id=job["id"],
                    expected_job_id=preempted_id,
                )
            executor.wake("intelligence")
        return {
            "job": job,
            "meeting_id": meeting_id,
            "trigger_type": "user_request",
            "accepted": True,
        }

    def _parse_coach_request(self, payload):
        user_request = " ".join(str(payload.get("request") or payload.get("user_request") or "").split())
        intent = payload.get("intent")
        if intent is not None and (
            not isinstance(intent, str)
            or intent not in {"ask_question", "compare_options", "formulate_response", "freeform"}
        ):
            raise HTTPException(status_code=422, detail="unsupported participation intent")
        if not user_request and intent is None:
            raise HTTPException(status_code=422, detail="request must not be empty")
        if len(user_request) > 4_000:
            raise HTTPException(status_code=422, detail="request must not exceed 4000 characters")
        answer_id = " ".join(str(payload.get("answer_id") or "").split()) or None
        if answer_id is not None and len(answer_id) > 240:
            raise HTTPException(status_code=422, detail="answer_id must not exceed 240 characters")
        return user_request, intent, answer_id

    def _parse_coach_evidence_selection(self, payload):
        topic_id = payload.get("topic_id")
        expected_basis_revision = payload.get("expected_basis_revision")
        selected_segment_ids = payload.get("selected_segment_ids") or []
        if topic_id is not None and (not isinstance(topic_id, str) or not topic_id.strip() or len(topic_id) > 240):
            raise HTTPException(status_code=422, detail="invalid topic_id")
        if expected_basis_revision is not None and (
            type(expected_basis_revision) is not int or expected_basis_revision < 1
        ):
            raise HTTPException(status_code=422, detail="invalid expected_basis_revision")
        if (
            not isinstance(selected_segment_ids, list)
            or len(selected_segment_ids) > 16
            or any(not isinstance(item, str) or not item.strip() or len(item) > 240 for item in selected_segment_ids)
        ):
            raise HTTPException(status_code=422, detail="invalid selected_segment_ids")
        return topic_id, expected_basis_revision, selected_segment_ids

    async def _submit_realtime_coach_request(
        self,
        intent,
        meeting_id,
        user_request,
        idempotency_key,
        answer_id,
        topic_id,
        expected_basis_revision,
        selected_segment_ids,
    ):
        try:
            source_evidence = []
            if intent is not None and self.knowledge_repository is not None:
                snapshot = self._require_v2_persistence().get_snapshot(meeting_id, segment_limit=12)
                query = user_request or " ".join(
                    str(item.get("normalized_text") or item.get("text") or "")
                    for item in snapshot.get("segments", [])[-3:]
                )
                source_evidence = retrieve_meeting_knowledge(
                    self.knowledge_repository,
                    meeting_id,
                    query[:200],
                    include_attachments=True,
                    prefer_complete_attachments=True, include_fallback=False,
                )
            job = await asyncio.to_thread(
                self._require_v2_persistence().enqueue_user_coach_request,
                meeting_id=meeting_id,
                user_request=user_request,
                idempotency_key=idempotency_key,
                now_ms=time.time_ns() // 1_000_000,
                answer_id=answer_id,
                intent=intent,
                topic_id=topic_id,
                expected_basis_revision=expected_basis_revision,
                selected_segment_ids=selected_segment_ids,
                source_evidence=source_evidence,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found") from None
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            detail = str(exc)
            status_code = (
                409
                if any(
                    marker in detail
                    for marker in (
                        "not live",
                        "还没有可供教练分析",
                        "尚未形成可验证的语义段落",
                        "requires llm_first",
                    )
                )
                else 422
            )
            raise HTTPException(status_code=status_code, detail=detail) from exc
        return job
