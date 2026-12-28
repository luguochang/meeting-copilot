"""Compatibility entry point for the normalized SQLite store."""

from __future__ import annotations

import hashlib as hashlib
import json as json
import math as math
import os as os
import re as re
import sqlite3 as sqlite3
import time as time
import unicodedata as unicodedata
from contextlib import contextmanager as contextmanager
from difflib import SequenceMatcher as SequenceMatcher
from pathlib import Path as Path, PurePosixPath as PurePosixPath
from threading import RLock as RLock
from typing import (
    Any as Any,
    Callable as Callable,
    Iterator as Iterator,
    Mapping as Mapping,
    Sequence as Sequence,
)

from .application_schema import (
    bootstrap_application_schema as bootstrap_application_schema,
    fallback_meeting_title as fallback_meeting_title,
)
from .audio_assets import (
    audio_chunk_journal_sha256 as audio_chunk_journal_sha256,
    resolve_realtime_recording_layout as resolve_realtime_recording_layout,
)
from .coach_lifecycle import (
    coach_decision_replaces_prior_intervention as coach_decision_replaces_prior_intervention,
)
from .coach_ui_render_receipt import publication_marker as publication_marker
from .discussion_persistence import (
    DiscussionPersistence as DiscussionPersistence,
    participation_request as participation_request,
    validate_participation_current_need as validate_participation_current_need,
)
from .discussion_state_diagnostics import sanitize_state_failure_output as sanitize_state_failure_output
from .knowledge_context import source_evidence_state as source_evidence_state
from .meeting_state_extractor import extract_meeting_state as extract_meeting_state
from .recording_status import (
    recording_attempt_failed as recording_attempt_failed,
    recording_needs_assembly as recording_needs_assembly,
)
from .repositories.acceptance_evidence import AcceptanceEvidenceMixin as _AcceptanceEvidenceMixin
from .repositories.answer_context_evidence import AnswerContextEvidenceMixin as _AnswerContextEvidenceMixin
from .repositories.answer_job_state import AnswerJobStateMixin as _AnswerJobStateMixin
from .repositories.ask_threads import AskThreadsMixin as _AskThreadsMixin
from .repositories.audio_assets import AudioAssetsMixin as _AudioAssetsMixin
from .repositories.audio_chunks import AudioChunksMixin as _AudioChunksMixin
from .repositories.audio_rows import (
    AudioRowsMixin as _AudioRowsMixin,
    audio_chunk_from_row as _audio_chunk_from_row,
)
from .repositories.coach_history import CoachHistoryMixin as _CoachHistoryMixin
from .repositories.coach_job_refresh import CoachJobRefreshMixin as _CoachJobRefreshMixin
from .repositories.coach_job_requests import CoachJobRequestsMixin as _CoachJobRequestsMixin
from .repositories.connection import ConnectionMixin as _ConnectionMixin
from .repositories.constants import (
    _DOCUMENT_KIND_PATTERN as _DOCUMENT_KIND_PATTERN,
    _MANAGED_MEETING_ID_PATTERN as _MANAGED_MEETING_ID_PATTERN,
    _REALTIME_PROVIDER_CIRCUIT_COLUMNS as _REALTIME_PROVIDER_CIRCUIT_COLUMNS,
    _REALTIME_PROVIDER_IDENTITY_PATTERN as _REALTIME_PROVIDER_IDENTITY_PATTERN,
    _SEMANTIC_SENTENCE_END_RE as _SEMANTIC_SENTENCE_END_RE,
    _SPEAKER_ID_PATTERN as _SPEAKER_ID_PATTERN,
    _SPEAKER_LABEL_FORBIDDEN_PATTERN as _SPEAKER_LABEL_FORBIDDEN_PATTERN,
    _TITLE_FORBIDDEN_PATTERN as _TITLE_FORBIDDEN_PATTERN,
    AGENT_WORK_ITEM_EVIDENCE_RELATIONS as AGENT_WORK_ITEM_EVIDENCE_RELATIONS,
    AGENT_WORK_ITEM_STATES as AGENT_WORK_ITEM_STATES,
    COACH_SOFT_DELIVERY_CUTOFF_MS as COACH_SOFT_DELIVERY_CUTOFF_MS,
    DATA_DELETION_SCOPES as DATA_DELETION_SCOPES,
    DATA_DELETION_TRIGGERS as DATA_DELETION_TRIGGERS,
    DEFAULT_EVENT_PAGE_LIMIT as DEFAULT_EVENT_PAGE_LIMIT,
    DEFAULT_RETENTION_POLICY as DEFAULT_RETENTION_POLICY,
    DUAL_RECORDING_TRACKS as DUAL_RECORDING_TRACKS,
    IMPORT_JOB_STAGES as IMPORT_JOB_STAGES,
    INTELLIGENCE_DEBOUNCE_MS as INTELLIGENCE_DEBOUNCE_MS,
    INTELLIGENCE_DEEP_BUDGET_MS as INTELLIGENCE_DEEP_BUDGET_MS,
    INTELLIGENCE_MAX_BATCH_SEGMENTS as INTELLIGENCE_MAX_BATCH_SEGMENTS,
    INTELLIGENCE_MIN_EXECUTION_BUDGET_MS as INTELLIGENCE_MIN_EXECUTION_BUDGET_MS,
    INTELLIGENCE_REALTIME_BUDGET_MS as INTELLIGENCE_REALTIME_BUDGET_MS,
    INTELLIGENCE_TIMING_SCHEMA_VERSION as INTELLIGENCE_TIMING_SCHEMA_VERSION,
    JOB_STATUSES as JOB_STATUSES,
    MAX_EVENT_PAGE_LIMIT as MAX_EVENT_PAGE_LIMIT,
    MAX_NOTE_BODY_BYTES as MAX_NOTE_BODY_BYTES,
    MAX_NOTE_EVIDENCE_ITEMS as MAX_NOTE_EVIDENCE_ITEMS,
    MAX_NOTE_EVIDENCE_QUOTE_CHARACTERS as MAX_NOTE_EVIDENCE_QUOTE_CHARACTERS,
    MAX_NOTE_TITLE_CHARACTERS as MAX_NOTE_TITLE_CHARACTERS,
    MAX_REALTIME_PROVIDER_RESERVATION_TTL_MS as MAX_REALTIME_PROVIDER_RESERVATION_TTL_MS,
    MAX_REVIEW_DOCUMENT_BYTES as MAX_REVIEW_DOCUMENT_BYTES,
    MIN_RETENTION_RUN_INTERVAL_MS as MIN_RETENTION_RUN_INTERVAL_MS,
    PUBLIC_JOB_ERROR_CLASSES as PUBLIC_JOB_ERROR_CLASSES,
    REALTIME_COACH_EPISODE_CONTIGUOUS_GAP_MS as REALTIME_COACH_EPISODE_CONTIGUOUS_GAP_MS,
    REALTIME_PROVIDER_RESERVATION_EVENT_TYPE as REALTIME_PROVIDER_RESERVATION_EVENT_TYPE,
    REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE as REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE,
    RETENTION_POLICIES as RETENTION_POLICIES,
    RETENTION_POLICY_DAYS as RETENTION_POLICY_DAYS,
    REVIEW_DOCUMENT_KINDS as REVIEW_DOCUMENT_KINDS,
    REVIEW_JOB_DEADLINE_MS as REVIEW_JOB_DEADLINE_MS,
    REVIEW_JOB_KINDS as REVIEW_JOB_KINDS,
    SEMANTIC_PARAGRAPH_GAP_MS as SEMANTIC_PARAGRAPH_GAP_MS,
    SEMANTIC_PARAGRAPH_HARD_MAX_CHARACTERS as SEMANTIC_PARAGRAPH_HARD_MAX_CHARACTERS,
    SEMANTIC_PARAGRAPH_HARD_MAX_DURATION_MS as SEMANTIC_PARAGRAPH_HARD_MAX_DURATION_MS,
    SEMANTIC_PARAGRAPH_MIN_DURATION_MS as SEMANTIC_PARAGRAPH_MIN_DURATION_MS,
    SEMANTIC_PARAGRAPH_MIN_SENTENCES as SEMANTIC_PARAGRAPH_MIN_SENTENCES,
    SEMANTIC_PARAGRAPH_PROJECTION_VERSION as SEMANTIC_PARAGRAPH_PROJECTION_VERSION,
    SEMANTIC_PARAGRAPH_TARGET_MAX_CHARACTERS as SEMANTIC_PARAGRAPH_TARGET_MAX_CHARACTERS,
    SEMANTIC_PARAGRAPH_TARGET_MAX_DURATION_MS as SEMANTIC_PARAGRAPH_TARGET_MAX_DURATION_MS,
    SEMANTIC_PARAGRAPH_TARGET_MAX_SENTENCES as SEMANTIC_PARAGRAPH_TARGET_MAX_SENTENCES,
    SOURCE_DUPLICATE_MAX_TIMELINE_SKEW_MS as SOURCE_DUPLICATE_MAX_TIMELINE_SKEW_MS,
    SOURCE_DUPLICATE_MIN_SIMILARITY as SOURCE_DUPLICATE_MIN_SIMILARITY,
    SOURCE_DUPLICATE_MIN_TEXT_CHARS as SOURCE_DUPLICATE_MIN_TEXT_CHARS,
    TITLE_SOURCES as TITLE_SOURCES,
    TRANSCRIPT_SOURCE_TRACKS as TRANSCRIPT_SOURCE_TRACKS,
    _coach_soft_delivery_cutoff_ms as _coach_soft_delivery_cutoff_ms,
)
from .repositories.correction_reconciliation import (
    CorrectionReconciliationMixin as _CorrectionReconciliationMixin,
)
from .repositories.data_purge import DataPurgeMixin as _DataPurgeMixin
from .repositories.deletion_jobs import DeletionJobsMixin as _DeletionJobsMixin
from .repositories.entity_changes import EntityChangeMixin as _EntityChangeMixin
from .repositories.entity_storage import EntityStorageMixin as _EntityStorageMixin
from .repositories.errors import (
    IntelligenceDeadlineExceeded as IntelligenceDeadlineExceeded,
    IntelligenceEvidenceSuperseded as IntelligenceEvidenceSuperseded,
    IntelligenceProjectionError as IntelligenceProjectionError,
    JobLeaseLostError as JobLeaseLostError,
    MeetingDeletedError as MeetingDeletedError,
    RecordingRecoveryConflict as RecordingRecoveryConflict,
    ReviewDocumentConflict as ReviewDocumentConflict,
    ReviewSourceChangedError as ReviewSourceChangedError,
    SpeakerAttributionConflict as SpeakerAttributionConflict,
    SpeakerAttributionRevisionConflict as SpeakerAttributionRevisionConflict,
    SpeakerLabelConflict as SpeakerLabelConflict,
    StaleEvidenceError as StaleEvidenceError,
    TranscriptRevisionIdentityConflict as TranscriptRevisionIdentityConflict,
)
from .repositories.event_pages import EventPagesMixin as _EventPagesMixin
from .repositories.import_jobs import ImportJobsMixin as _ImportJobsMixin
from .repositories.import_results import ImportResultsMixin as _ImportResultsMixin
from .repositories.imported_audio import ImportedAudioMixin as _ImportedAudioMixin
from .repositories.intelligence_coach_publication import (
    IntelligenceCoachPublicationMixin as _IntelligenceCoachPublicationMixin,
)
from .repositories.intelligence_context import (
    _LOCAL_REFLEX_EVENT_TYPES as _LOCAL_REFLEX_EVENT_TYPES,
    _coach_decision_has_pi_provider_attempt as _coach_decision_has_pi_provider_attempt,
    _coach_episode_descriptors_are_contiguous as _coach_episode_descriptors_are_contiguous,
    _eligible_coach_candidate_events as _eligible_coach_candidate_events,
    _intelligence_event_context as _intelligence_event_context,
    _intelligence_timing_envelope as _intelligence_timing_envelope,
    _normalized_coach_episode_descriptor as _normalized_coach_episode_descriptor,
    _normalized_coach_episode_speaker_key as _normalized_coach_episode_speaker_key,
    _require_local_reflex_provenance as _require_local_reflex_provenance,
    _timing_ms as _timing_ms,
    deep_intelligence_deadline_at_ms as deep_intelligence_deadline_at_ms,
    intelligence_deadline_at_ms as intelligence_deadline_at_ms,
    intelligence_next_attempt_at_ms as intelligence_next_attempt_at_ms,
)
from .repositories.intelligence_discussion import IntelligenceDiscussionMixin as _IntelligenceDiscussionMixin
from .repositories.intelligence_event_publication import (
    IntelligenceEventPublicationMixin as _IntelligenceEventPublicationMixin,
)
from .repositories.intelligence_evidence import IntelligenceEvidenceMixin as _IntelligenceEvidenceMixin
from .repositories.intelligence_response import IntelligenceResponseMixin as _IntelligenceResponseMixin
from .repositories.job_claims import JobClaimsMixin as _JobClaimsMixin
from .repositories.job_lifecycle import JobLifecycleMixin as _JobLifecycleMixin
from .repositories.meeting_close import MeetingCloseMixin as _MeetingCloseMixin
from .repositories.meeting_events import MeetingEventMixin as _MeetingEventMixin
from .repositories.meeting_history import MeetingHistoryMixin as _MeetingHistoryMixin
from .repositories.meeting_snapshot import MeetingSnapshotMixin as _MeetingSnapshotMixin
from .repositories.meeting_transcripts import MeetingTranscriptsMixin as _MeetingTranscriptsMixin
from .repositories.meetings import MeetingStoreMixin as _MeetingStoreMixin
from .repositories.note_creation import NoteCreationMixin as _NoteCreationMixin
from .repositories.notes import NotesMixin as _NotesMixin
from .repositories.paragraph_rebuild import ParagraphRebuildMixin as _ParagraphRebuildMixin
from .repositories.projection_utils import (
    _bounded_confidence as _bounded_confidence,
    _capture_freshness_summary as _capture_freshness_summary,
    _compact_evidence as _compact_evidence,
    _entity_content_key as _entity_content_key,
    _json_dump as _json_dump,
    _merge_semantic_checkpoint_text as _merge_semantic_checkpoint_text,
    _project_terminal_correction_status as _project_terminal_correction_status,
    _review_content_json as _review_content_json,
    _semantic_sentence_count as _semantic_sentence_count,
    _stable_id as _stable_id,
    transcript_evidence_hash as transcript_evidence_hash,
    transcript_revision_requires_refresh as transcript_revision_requires_refresh,
)
from .repositories.provider_admission import ProviderAdmissionMixin as _ProviderAdmissionMixin
from .repositories.provider_circuit import ProviderCircuitMixin as _ProviderCircuitMixin
from .repositories.provider_completion import ProviderCompletionMixin as _ProviderCompletionMixin
from .repositories.recording_exports import RecordingExportsMixin as _RecordingExportsMixin
from .repositories.recording_recovery import RecordingRecoveryMixin as _RecordingRecoveryMixin
from .repositories.recording_seal import RecordingSealMixin as _RecordingSealMixin
from .repositories.recording_sessions import RecordingSessionsMixin as _RecordingSessionsMixin
from .repositories.retention import RetentionMixin as _RetentionMixin
from .repositories.review_documents import ReviewDocumentsMixin as _ReviewDocumentsMixin
from .repositories.review_job_requests import ReviewJobRequestsMixin as _ReviewJobRequestsMixin
from .repositories.review_publication import ReviewPublicationMixin as _ReviewPublicationMixin
from .repositories.revision_dependencies import RevisionDependenciesMixin as _RevisionDependenciesMixin
from .repositories.rows import RowConversionMixin as _RowConversionMixin
from .repositories.semantic_paragraphs import SemanticParagraphMixin as _SemanticParagraphMixin
from .repositories.speaker_attributions import SpeakerAttributionMixin as _SpeakerAttributionMixin
from .repositories.speaker_turns import SpeakerTurnMixin as _SpeakerTurnMixin
from .repositories.suggestion_commit import SuggestionCommitMixin as _SuggestionCommitMixin
from .repositories.suggestion_draft import SuggestionDraftMixin as _SuggestionDraftMixin
from .repositories.transcript_final import TranscriptFinalMixin as _TranscriptFinalMixin
from .repositories.transcript_final_events import TranscriptFinalEventMixin as _TranscriptFinalEventMixin
from .repositories.transcript_final_jobs import TranscriptFinalJobMixin as _TranscriptFinalJobMixin
from .repositories.transcript_revision import TranscriptRevisionMixin as _TranscriptRevisionMixin
from .repositories.validation import (
    _normalized_realtime_provider_attempt_generation as _normalized_realtime_provider_attempt_generation,
    _normalized_realtime_provider_attempt_token as _normalized_realtime_provider_attempt_token,
    _positive_int_or_error as _positive_int_or_error,
    _public_job_error_class as _public_job_error_class,
    _public_job_error_message as _public_job_error_message,
    _required as _required,
    _source_duplicate_similarity as _source_duplicate_similarity,
    _source_duplicate_text as _source_duplicate_text,
    _source_duplicate_timeline_matches as _source_duplicate_timeline_matches,
    _validated_deletion_scope as _validated_deletion_scope,
    _validated_deletion_trigger as _validated_deletion_trigger,
    _validated_document_kind as _validated_document_kind,
    _validated_import_stage as _validated_import_stage,
    _validated_managed_paths as _validated_managed_paths,
    _validated_retention_policy as _validated_retention_policy,
    _validated_speaker_confidence as _validated_speaker_confidence,
    _validated_speaker_id as _validated_speaker_id,
    _validated_speaker_label as _validated_speaker_label,
    _validated_title as _validated_title,
    _validated_title_source as _validated_title_source,
    _validated_transcript_source_track as _validated_transcript_source_track,
)
from .repositories.work_item_projection import WorkItemProjectionMixin as _WorkItemProjectionMixin
from .repositories.work_items import WorkItemsMixin as _WorkItemsMixin
from .storage_governance import (
    ensure_private_directory as ensure_private_directory,
    harden_private_file as harden_private_file,
    harden_sqlite_files as harden_sqlite_files,
)
from .transcript_recovery_persistence import (
    TranscriptRecoveryPersistence as TranscriptRecoveryPersistence,
    order_transcript_for_reading as order_transcript_for_reading,
)


class V2Persistence(
    _ConnectionMixin,
    _ProviderCircuitMixin,
    _ProviderAdmissionMixin,
    _ProviderCompletionMixin,
    _MeetingEventMixin,
    _EntityStorageMixin,
    _EntityChangeMixin,
    _MeetingStoreMixin,
    _SpeakerTurnMixin,
    _SpeakerAttributionMixin,
    _ParagraphRebuildMixin,
    _SemanticParagraphMixin,
    _TranscriptFinalMixin,
    _CoachJobRequestsMixin,
    _JobClaimsMixin,
    _CoachJobRefreshMixin,
    _JobLifecycleMixin,
    _AnswerJobStateMixin,
    _AnswerContextEvidenceMixin,
    _TranscriptRevisionMixin,
    _RevisionDependenciesMixin,
    _IntelligenceCoachPublicationMixin,
    _IntelligenceResponseMixin,
    _SuggestionDraftMixin,
    _MeetingCloseMixin,
    _ImportJobsMixin,
    _ImportResultsMixin,
    _RecordingSessionsMixin,
    _ImportedAudioMixin,
    _RecordingSealMixin,
    _AudioChunksMixin,
    _RecordingRecoveryMixin,
    _RecordingExportsMixin,
    _DeletionJobsMixin,
    _DataPurgeMixin,
    _RetentionMixin,
    _ReviewDocumentsMixin,
    _ReviewJobRequestsMixin,
    _ReviewPublicationMixin,
    _SuggestionCommitMixin,
    _MeetingSnapshotMixin,
    _AcceptanceEvidenceMixin,
    _MeetingTranscriptsMixin,
    _MeetingHistoryMixin,
    _AudioAssetsMixin,
    _EventPagesMixin,
    _CoachHistoryMixin,
    _AskThreadsMixin,
    _NoteCreationMixin,
    _NotesMixin,
    _WorkItemProjectionMixin,
    _WorkItemsMixin,
    _CorrectionReconciliationMixin,
    _RowConversionMixin,
    _AudioRowsMixin,
    _IntelligenceDiscussionMixin,
    _IntelligenceEventPublicationMixin,
    _IntelligenceEvidenceMixin,
    _TranscriptFinalEventMixin,
    _TranscriptFinalJobMixin,
    DiscussionPersistence,
    TranscriptRecoveryPersistence,
):
    """Additive normalized persistence and durable outbox/job storage.

    Normalized rows are the source of truth. ``meeting_events`` is an outbox
    used to notify consumers after the owning transaction commits; it is not a
    second event-sourced copy of meeting state.
    """

    @staticmethod
    def _audio_chunk_dict(row: sqlite3.Row) -> dict[str, Any]:
        # Keep the original class-level validation hook.
        return _audio_chunk_from_row(row, V2Persistence._normalize_audio_chunk_source_range)
