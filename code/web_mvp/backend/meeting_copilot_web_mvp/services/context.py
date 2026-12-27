from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from meeting_copilot_web_mvp.repository import InMemorySessionRepository, JsonFileSessionRepository
from meeting_copilot_web_mvp.sqlite_repository import SqliteSessionRepository

from ..routers.demo_sessions import DemoSessionsMixin
from ..routers.entities import EntitiesMixin
from ..routers.governance import GovernanceMixin
from ..routers.health import HealthMixin
from ..routers.live_audio import LiveAudioMixin
from ..routers.live_events import LiveEventsMixin
from ..routers.live_suggestions import LiveSuggestionsMixin
from ..routers.meeting_audio import MeetingAudioMixin
from ..routers.meeting_end import MeetingEndMixin
from ..routers.meeting_events import MeetingEventsMixin
from ..routers.meeting_preparation import MeetingPreparationMixin
from ..routers.meeting_reads import MeetingReadsMixin
from ..routers.meetings import MeetingsMixin
from ..routers.notes import NotesMixin
from ..routers.provider_health import ProviderHealthMixin
from ..routers.provider_runtime import ProviderRuntimeMixin
from ..routers.questions import QuestionsMixin
from ..routers.recording_import import RecordingImportMixin
from ..routers.review import ReviewMixin
from ..routers.review_delivery import ReviewDeliveryMixin
from ..routers.session_exports import SessionExportsMixin
from ..routers.session_management import SessionManagementMixin
from ..routers.sessions import SessionsMixin
from ..routers.settings import SettingsMixin
from ..routers.workbench import WorkbenchMixin
from .application_setup import ApplicationSetupMixin
from .ask_stream import AskStreamMixin
from .capture_journal import CaptureJournalMixin
from .capture_policy import CapturePolicyMixin
from .correction_priority import CorrectionPriorityMixin
from .correction_provider_attempt import CorrectionProviderAttemptMixin
from .correction_reservation import CorrectionReservationMixin
from .correction_result_projection import CorrectionResultProjectionMixin
from .demo_content import DemoContentMixin
from .demo_live_derivations import DemoLiveDerivationsMixin
from .discussion_state_execution import DiscussionStateExecutionMixin
from .due_coach_refresh import DueCoachRefreshMixin
from .durable_answer_jobs import DurableAnswerJobsMixin
from .durable_correction_jobs import DurableCorrectionJobsMixin
from .durable_jobs import DurableJobsMixin
from .durable_suggestion_jobs import DurableSuggestionJobsMixin
from .file_import_execution import FileImportExecutionMixin
from .file_import_upload import FileImportUploadMixin
from .file_session_transcription import FileSessionTranscriptionMixin
from .formal_events import FormalEventsMixin
from .formal_evidence import FormalEvidenceMixin
from .formal_snapshot import FormalSnapshotMixin
from .import_worker import ImportWorkerMixin
from .intelligence_candidate_policy import IntelligenceCandidatePolicyMixin
from .intelligence_commit import IntelligenceCommitMixin
from .intelligence_deadlines import IntelligenceDeadlinesMixin
from .intelligence_decision import IntelligenceDecisionMixin
from .intelligence_evidence import IntelligenceEvidenceMixin
from .intelligence_execution import IntelligenceExecutionMixin
from .intelligence_job import IntelligenceJobMixin
from .intelligence_job_admission import IntelligenceJobAdmissionMixin
from .intelligence_local_reflex import IntelligenceLocalReflexMixin
from .intelligence_pi_execution import IntelligencePiExecutionMixin
from .intelligence_policy import IntelligencePolicyMixin
from .intelligence_preflight import IntelligencePreflightMixin
from .intelligence_provider import IntelligenceProviderMixin
from .intelligence_provider_calls import IntelligenceProviderCallsMixin
from .intelligence_provider_metrics import IntelligenceProviderMetricsMixin
from .intelligence_provider_trace import IntelligenceProviderTraceMixin
from .intelligence_request import IntelligenceRequestMixin
from .intelligence_reservation import IntelligenceReservationMixin
from .intelligence_semantic_execution import IntelligenceSemanticExecutionMixin
from .intelligence_timeout_reflex import IntelligenceTimeoutReflexMixin
from .job_dispatch import JobDispatchMixin
from .job_lifecycle import JobLifecycleMixin
from .job_provenance import JobProvenanceMixin
from .live_auto_suggestions import LiveAutoSuggestionsMixin
from .live_derivation_responses import LiveDerivationResponsesMixin
from .live_exports import LiveExportsMixin
from .live_job_evidence import LiveJobEvidenceMixin
from .live_realtime_correction import LiveRealtimeCorrectionMixin
from .live_session_deletion import LiveSessionDeletionMixin
from .local_asr_event_import import LocalAsrEventImportMixin
from .meeting_assets import MeetingAssetsMixin
from .meeting_capture_stream import MeetingCaptureStreamMixin
from .meeting_coach import MeetingCoachMixin
from .meeting_completion import MeetingCompletionMixin
from .meeting_profiles import MeetingProfilesMixin
from .post_meeting_jobs import PostMeetingJobsMixin
from .profiled_final import ProfiledFinalMixin
from .project_admission import ProjectAdmissionMixin
from .provider_budget import ProviderBudgetMixin
from .provider_configuration import WebProviderConfigurationMixin
from .provider_diagnostics import ProviderDiagnosticsMixin
from .provider_lanes import ProviderLanesMixin
from .provider_verification import ProviderVerificationMixin
from .runtime_setup import RuntimeSetupMixin
from .session_bundle_deletion import SessionBundleDeletionMixin
from .shutdown import ShutdownMixin
from .snapshot_capabilities import SnapshotCapabilitiesMixin
from .startup import StartupMixin
from .trace_completion import TraceCompletionMixin
from .usage_accounting import UsageAccountingMixin


@dataclass(eq=False, repr=False)
class AppContext(
    ApplicationSetupMixin,
    RuntimeSetupMixin,
    AskStreamMixin,
    FileImportExecutionMixin,
    FileImportUploadMixin,
    FormalEventsMixin,
    FormalSnapshotMixin,
    MeetingAssetsMixin,
    MeetingCoachMixin,
    MeetingCompletionMixin,
    ProfiledFinalMixin,
    ProviderBudgetMixin,
    WebProviderConfigurationMixin,
    ProviderDiagnosticsMixin,
    ProviderVerificationMixin,
    SnapshotCapabilitiesMixin,
    CorrectionProviderAttemptMixin,
    CorrectionReservationMixin,
    CorrectionResultProjectionMixin,
    DemoLiveDerivationsMixin,
    DiscussionStateExecutionMixin,
    DueCoachRefreshMixin,
    DurableAnswerJobsMixin,
    DurableCorrectionJobsMixin,
    DurableSuggestionJobsMixin,
    FileSessionTranscriptionMixin,
    IntelligenceJobAdmissionMixin,
    LiveAutoSuggestionsMixin,
    LiveDerivationResponsesMixin,
    LiveJobEvidenceMixin,
    LiveRealtimeCorrectionMixin,
    LiveSessionDeletionMixin,
    LocalAsrEventImportMixin,
    MeetingCaptureStreamMixin,
    SessionBundleDeletionMixin,
    IntelligenceCandidatePolicyMixin,
    IntelligenceCommitMixin,
    IntelligenceDeadlinesMixin,
    IntelligenceDecisionMixin,
    IntelligenceEvidenceMixin,
    IntelligenceExecutionMixin,
    IntelligenceJobMixin,
    IntelligenceLocalReflexMixin,
    IntelligencePiExecutionMixin,
    IntelligencePolicyMixin,
    IntelligencePreflightMixin,
    IntelligenceProviderMixin,
    IntelligenceProviderCallsMixin,
    IntelligenceProviderMetricsMixin,
    IntelligenceProviderTraceMixin,
    IntelligenceRequestMixin,
    IntelligenceReservationMixin,
    IntelligenceSemanticExecutionMixin,
    IntelligenceTimeoutReflexMixin,
    JobLifecycleMixin,
    TraceCompletionMixin,
    MeetingProfilesMixin,
    FormalEvidenceMixin,
    CapturePolicyMixin,
    ImportWorkerMixin,
    CaptureJournalMixin,
    ProviderLanesMixin,
    UsageAccountingMixin,
    HealthMixin,
    GovernanceMixin,
    MeetingPreparationMixin,
    ProjectAdmissionMixin,
    MeetingsMixin,
    RecordingImportMixin,
    MeetingReadsMixin,
    NotesMixin,
    QuestionsMixin,
    ReviewMixin,
    ReviewDeliveryMixin,
    MeetingEndMixin,
    EntitiesMixin,
    MeetingEventsMixin,
    MeetingAudioMixin,
    WorkbenchMixin,
    ProviderHealthMixin,
    ProviderRuntimeMixin,
    SettingsMixin,
    LiveAudioMixin,
    DemoSessionsMixin,
    SessionsMixin,
    LiveEventsMixin,
    LiveSuggestionsMixin,
    DemoContentMixin,
    LiveExportsMixin,
    SessionExportsMixin,
    SessionManagementMixin,
    JobProvenanceMixin,
    CorrectionPriorityMixin,
    JobDispatchMixin,
    PostMeetingJobsMixin,
    DurableJobsMixin,
    StartupMixin,
    ShutdownMixin,
):
    """One FastAPI instance and its repositories, workers, and request handlers."""

    repository: InMemorySessionRepository | JsonFileSessionRepository | SqliteSessionRepository | None
    data_dir: str | Path | None
    allow_fake_asr_fallback: bool
    prewarm_funasr: bool
    semantic_projection_mode: str
    frontend_dir: str | Path | None
