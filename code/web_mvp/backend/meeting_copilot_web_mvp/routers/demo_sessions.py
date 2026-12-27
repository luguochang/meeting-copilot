from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Response

from meeting_copilot_web_mvp.asr_live_events import ASR_LIVE_SOURCE, ASR_LIVE_TRACE_KIND, build_asr_live_events
from meeting_copilot_web_mvp.demo_evaluation import evaluate_demo_snapshot
from meeting_copilot_web_mvp.demo_fixtures import list_demo_fixtures, session_payload_from_fixture
from meeting_copilot_web_mvp.live_events import build_mock_live_events, event_source_metadata
from meeting_copilot_web_mvp.replay_events import build_replay_events

from ..schemas.sessions import CreateAsrLiveSessionRequest, CreateFixtureSessionRequest
from ..services.app_constants import REPO_ROOT
from ..services.live_history import _asr_live_event_source_metadata


class DemoSessionsMixin:
    def root_index(self) -> Response:
        # Redirect to V2 workbench by default
        return Response(
            status_code=302,
            headers={"Location": "/workbench"},
        )

    def demo_fixtures(self) -> dict[str, Any]:
        return {"fixtures": list_demo_fixtures()}

    def create_demo_fixture_session(
        self,
        fixture_id: str,
        payload: CreateFixtureSessionRequest,
    ) -> dict[str, Any]:
        try:
            session_payload, metadata = session_payload_from_fixture(
                fixture_id,
                session_id=payload.session_id,
            )
            snapshot = self.repo.create(
                session_id=session_payload["session_id"],
                transcript_report=session_payload["transcript_report"],
                analysis=session_payload["analysis"],
                state_events=session_payload["state_events"],
                llm_usage=session_payload.get("llm_usage"),
                degradation_reasons=session_payload.get("degradation_reasons"),
                metadata={"expected_gap_rule_count": int(metadata["expected_gap_rule_count"])},
            )
            evaluation_summary = evaluate_demo_snapshot(
                snapshot,
                expected_gap_rule_count=int(metadata["expected_gap_rule_count"]),
                source=str(metadata["source"]),
            )
            replay_events = build_replay_events(
                snapshot,
                evaluation_summary=evaluation_summary,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        metadata.pop("expected_gap_rule_count", None)
        return {
            "metadata": metadata,
            "snapshot": snapshot,
            "evaluation_summary": evaluation_summary,
            "replay_events": replay_events,
        }

    def create_mock_live_fixture_session(
        self,
        fixture_id: str,
        payload: CreateFixtureSessionRequest,
    ) -> dict[str, Any]:
        try:
            session_payload, metadata = session_payload_from_fixture(
                fixture_id,
                session_id=payload.session_id,
            )
            snapshot = self.repo.create(
                session_id=session_payload["session_id"],
                transcript_report=session_payload["transcript_report"],
                analysis=session_payload["analysis"],
                state_events=session_payload["state_events"],
                llm_usage=session_payload.get("llm_usage"),
                degradation_reasons=session_payload.get("degradation_reasons"),
                metadata={
                    "expected_gap_rule_count": int(metadata["expected_gap_rule_count"]),
                    "live_mode": "mock_fixture_stream",
                },
            )
            evaluation_summary = evaluate_demo_snapshot(
                snapshot,
                expected_gap_rule_count=int(metadata["expected_gap_rule_count"]),
                source="live_mock_stream",
            )
            live_events = build_mock_live_events(
                snapshot,
                evaluation_summary=evaluation_summary,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        metadata.pop("expected_gap_rule_count", None)
        metadata["live_mode"] = "mock_fixture_stream"
        return {
            "metadata": metadata,
            "snapshot": snapshot,
            "evaluation_summary": evaluation_summary,
            "event_source": event_source_metadata(),
            "live_events": live_events,
        }

    def create_asr_live_mock_session(self, payload: CreateAsrLiveSessionRequest) -> dict[str, Any]:
        # Generate session_id if not provided
        session_id = payload.session_id or f"mock-{uuid.uuid4().hex[:12]}"

        # Load streaming_events from fixture if fixture_id provided
        streaming_events = payload.streaming_events
        if payload.fixture_id:
            fixture_file = REPO_ROOT / "configs" / "asr_providers" / f"mock-streaming-events.{payload.fixture_id}.json"
            if not fixture_file.exists():
                raise HTTPException(
                    status_code=404,
                    detail=f"Fixture not found: {payload.fixture_id}. Available fixtures: release-review",
                )
            try:
                with open(fixture_file, "r", encoding="utf-8") as f:
                    streaming_events = json.load(f)
            except (IOError, json.JSONDecodeError) as exc:
                raise HTTPException(status_code=500, detail=f"Failed to load fixture: {exc}") from exc

        if not streaming_events:
            raise HTTPException(status_code=422, detail="Either 'streaming_events' or 'fixture_id' must be provided")

        try:
            live_events = build_asr_live_events(
                session_id=session_id,
                provider=payload.provider,
                streaming_events=streaming_events,
                is_mock=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        record = {
            "session_id": session_id,
            "provider": payload.provider,
            "is_mock": True,
            "provider_mode": "mock",
            "ingest_mode": "mock_asr_session",
            "source": ASR_LIVE_SOURCE,
            "trace_kind": ASR_LIVE_TRACE_KIND,
            "events": live_events,
        }
        try:
            self.asr_live_repo.create(record)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "session_id": session_id,
            "event_source": _asr_live_event_source_metadata(record),
            "live_events": live_events,
        }

    def register_demo_sessions(self, router: APIRouter) -> None:
        router.get("/")(self.root_index)
        router.get("/demo/fixtures")(self.demo_fixtures)
        router.post("/demo/fixtures/{fixture_id}/sessions", status_code=201)(self.create_demo_fixture_session)
        router.post("/live/mock/fixtures/{fixture_id}/sessions", status_code=201)(self.create_mock_live_fixture_session)
        router.post("/live/asr/mock/sessions", status_code=201)(self.create_asr_live_mock_session)
        router.post("/live/asr/local-event-files/sessions", status_code=201)(
            self.create_asr_live_session_from_local_event_file
        )
