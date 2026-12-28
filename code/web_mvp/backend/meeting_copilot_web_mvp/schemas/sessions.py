from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..services.app_constants import LLM_EXECUTION_HARD_MAX_CANDIDATES_PER_RUN


class CreateSessionRequest(BaseModel):
    session_id: str
    transcript_report: dict[str, Any]
    analysis: dict[str, Any]
    state_events: list[dict[str, Any]] = []
    llm_usage: dict[str, Any] | None = None
    degradation_reasons: list[str] = []


class UpdateCardStatusRequest(BaseModel):
    status: str


class CreateFixtureSessionRequest(BaseModel):
    session_id: str | None = None


class CreateAsrLiveSessionRequest(BaseModel):
    session_id: str | None = None
    provider: str = "local_mock_asr"
    streaming_events: list[dict[str, Any]] | None = None
    fixture_id: str | None = None  # New: load streaming_events from fixture


class CreateAsrLiveSessionFromEventFileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    provider: str = "local_asr_event_file"
    events_path: str


class CreateMacLocalShadowMvpDemoSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str


class CreateRealisticMeetingSimulationPackSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    profile: str = "standard"


class CreateMainlineAsrBlockedTrialSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str


class CreateMainlineTrialFeedbackExportClosureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1)
    feedback_entries: list[dict[str, Any]] = Field(default_factory=list)


class CreateLlmExecutionRunsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: str
    max_candidates: int | None = Field(default=None, ge=1, le=LLM_EXECUTION_HARD_MAX_CANDIDATES_PER_RUN)


class ReviewGenerationRequest(BaseModel):
    expected_job_id: str | None = Field(default=None, max_length=256)

    def observed_job_id(self) -> str | None:
        # An explicit null means this client saw no job. Older clients omit the field.
        return (self.expected_job_id or "") if "expected_job_id" in self.model_fields_set else None


class PatchAutoSuggestionStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paused: bool | None = None


class RunRealtimeCorrectionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


class _DurableCorrectionRequest(RunRealtimeCorrectionsRequest):
    anchor_segment_id: str
