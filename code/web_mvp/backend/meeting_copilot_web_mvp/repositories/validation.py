from __future__ import annotations

import math
import unicodedata
from difflib import SequenceMatcher
from pathlib import PurePosixPath
from typing import Any

from .constants import (
    _DOCUMENT_KIND_PATTERN,
    _MANAGED_MEETING_ID_PATTERN,
    _SPEAKER_ID_PATTERN,
    _SPEAKER_LABEL_FORBIDDEN_PATTERN,
    _TITLE_FORBIDDEN_PATTERN,
    DATA_DELETION_SCOPES,
    DATA_DELETION_TRIGGERS,
    IMPORT_JOB_STAGES,
    PUBLIC_JOB_ERROR_CLASSES,
    RETENTION_POLICIES,
    REVIEW_DOCUMENT_KINDS,
    SOURCE_DUPLICATE_MAX_TIMELINE_SKEW_MS,
    SOURCE_DUPLICATE_MIN_TEXT_CHARS,
    TITLE_SOURCES,
    TRANSCRIPT_SOURCE_TRACKS,
)
from .errors import IntelligenceProjectionError


def _required(value: str, field: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    return normalized


def _validated_speaker_id(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    if not _SPEAKER_ID_PATTERN.fullmatch(normalized):
        raise ValueError(
            "speaker_id must be 1-128 characters using letters, numbers, dot, underscore, colon, or hyphen"
        )
    return normalized


def _validated_speaker_confidence(
    value: float | None,
    *,
    speaker_id: str | None,
) -> float | None:
    if value is None:
        return None
    if speaker_id is None:
        raise ValueError("speaker_confidence requires speaker_id")
    if isinstance(value, bool):
        raise ValueError("speaker_confidence must be a number between 0 and 1")
    try:
        normalized = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("speaker_confidence must be a number between 0 and 1") from exc
    if not math.isfinite(normalized) or not 0 <= normalized <= 1:
        raise ValueError("speaker_confidence must be a number between 0 and 1")
    return normalized


def _validated_transcript_source_track(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if not normalized:
        return None
    if normalized not in TRANSCRIPT_SOURCE_TRACKS:
        raise ValueError(f"source_track must be one of {sorted(TRANSCRIPT_SOURCE_TRACKS)}")
    return normalized


def _source_duplicate_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(character for character in normalized if character.isalnum())


def _source_duplicate_similarity(left: str, right: str) -> float:
    normalized_left = _source_duplicate_text(left)
    normalized_right = _source_duplicate_text(right)
    if min(len(normalized_left), len(normalized_right)) < SOURCE_DUPLICATE_MIN_TEXT_CHARS:
        return 0.0
    ratio = SequenceMatcher(None, normalized_left, normalized_right, autojunk=False).ratio()
    shorter, longer = sorted((normalized_left, normalized_right), key=len)
    containment = len(shorter) / len(longer) if shorter in longer else 0.0
    return max(ratio, containment)


def _source_duplicate_timeline_matches(
    *,
    started_at_ms: int | None,
    ended_at_ms: int | None,
    candidate_started_at_ms: int | None,
    candidate_ended_at_ms: int | None,
) -> bool:
    if None in (
        started_at_ms,
        ended_at_ms,
        candidate_started_at_ms,
        candidate_ended_at_ms,
    ):
        return False
    start = int(started_at_ms)
    end = max(start, int(ended_at_ms))
    candidate_start = int(candidate_started_at_ms)
    candidate_end = max(candidate_start, int(candidate_ended_at_ms))
    return (
        start <= candidate_end + SOURCE_DUPLICATE_MAX_TIMELINE_SKEW_MS
        and candidate_start <= end + SOURCE_DUPLICATE_MAX_TIMELINE_SKEW_MS
    )


def _validated_speaker_label(value: str) -> str:
    normalized = " ".join(str(value or "").split())
    if not normalized:
        raise ValueError("speaker_label must not be empty")
    if len(normalized) > 80:
        raise ValueError("speaker_label must not exceed 80 characters")
    if _SPEAKER_LABEL_FORBIDDEN_PATTERN.search(normalized):
        raise ValueError("speaker_label contains forbidden control characters")
    return normalized


def _validated_title(value: Any) -> str:
    normalized = " ".join(str(value or "").split())
    if not normalized:
        raise ValueError("title must not be empty")
    if len(normalized) > 200:
        raise ValueError("title must not exceed 200 characters")
    if _TITLE_FORBIDDEN_PATTERN.search(normalized):
        raise ValueError("title contains path-unsafe or control characters")
    return normalized


def _validated_title_source(value: Any) -> str:
    normalized = _required(str(value or ""), "title_source").lower()
    if normalized not in TITLE_SOURCES:
        raise ValueError(f"title_source must be one of {sorted(TITLE_SOURCES)}")
    return normalized


def _validated_document_kind(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if not _DOCUMENT_KIND_PATTERN.fullmatch(normalized):
        raise ValueError("document_kind must use lowercase letters, digits, and underscores")
    if normalized not in REVIEW_DOCUMENT_KINDS:
        raise ValueError(f"document_kind must be one of {sorted(REVIEW_DOCUMENT_KINDS)}")
    return normalized


def _validated_import_stage(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in IMPORT_JOB_STAGES:
        raise ValueError(f"stage must be one of {list(IMPORT_JOB_STAGES)}")
    return normalized


def _validated_deletion_scope(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in DATA_DELETION_SCOPES:
        raise ValueError(f"deletion_scope must be one of {sorted(DATA_DELETION_SCOPES)}")
    return normalized


def _validated_deletion_trigger(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in DATA_DELETION_TRIGGERS:
        raise ValueError(f"requested_by must be one of {sorted(DATA_DELETION_TRIGGERS)}")
    return normalized


def _validated_retention_policy(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in RETENTION_POLICIES:
        raise ValueError(f"retention_policy must be one of {sorted(RETENTION_POLICIES)}")
    return normalized


def _validated_managed_paths(
    *,
    meeting_id: str,
    deletion_scope: str,
    managed_paths: list[str],
) -> list[str]:
    if not _MANAGED_MEETING_ID_PATTERN.fullmatch(meeting_id):
        raise ValueError("meeting_id is unsafe for managed deletion paths")
    normalized_paths: list[str] = []
    for value in managed_paths:
        path = _required(value, "managed_path")
        if "\\" in path:
            raise ValueError("managed_path must use POSIX separators")
        raw = PurePosixPath(path)
        parts = raw.parts
        is_audio_root = parts == ("audio_assets", meeting_id)
        is_import_root = parts == ("imports", meeting_id)
        is_preparation = parts == ("meeting_preparation", f"{meeting_id}.json")
        if (
            raw.is_absolute()
            or "." in parts
            or ".." in parts
            or not (is_audio_root or is_import_root or is_preparation)
        ):
            raise ValueError("managed_path is outside the meeting-owned data roots")
        normalized_paths.append(raw.as_posix())
    normalized_paths = sorted(set(normalized_paths))
    if deletion_scope in {"derived", "transcript"} and normalized_paths:
        raise ValueError(f"{deletion_scope} deletion must not include managed file paths")
    if deletion_scope in {"recording", "all"}:
        unexpected = [
            path
            for path in normalized_paths
            if path
            not in {
                f"audio_assets/{meeting_id}",
                f"imports/{meeting_id}",
                f"meeting_preparation/{meeting_id}.json",
            }
        ]
        if unexpected:
            raise ValueError("recording deletion contains an unsupported managed path")
    return normalized_paths


def _public_job_error_class(value: Any) -> str | None:
    normalized = str(value or "").strip()
    if not normalized:
        return None
    return normalized if normalized in PUBLIC_JOB_ERROR_CLASSES else "job_failed"


def _public_job_error_message(value: Any) -> str | None:
    error_class = _public_job_error_class(value)
    if error_class is None:
        return None
    messages = {
        "AutomaticCoachCorrectionDeferred": "正在等待本场文字校对，完成后继续分析。",
        "ProviderRuntimeNotConfiguredDeferred": "AI 模型尚未连接，连接后可重试。",
        "correction_provider_rates_not_configured": "转写精修未配置价格费率，已保留原始文字。",
        "correction_provider_budget_exhausted": "转写精修预算已用尽，已保留原始文字。",
        "correction_blocked_by_asr_quality": "转写质量未达到精修安全门槛，已保留原始文字。",
        "degraded_asr_session": "实时转写链路存在质量降级，未执行精修，已保留原始文字。",
        "CorrectionProviderPriorityDeferred": "实时教练优先处理中，转写精修将在其结束后继续。",
        "CorrectionProviderAvailabilityDeferred": "AI校对暂不可用，识别原文已保存，等待后续恢复检查。",
        "CorrectionLaneCapacityDeferred": "转写精修通道正在处理其他精修任务，将在通道空闲后继续。",
        "provider_not_synced": "AI 配置尚未同步到本地运行时。",
        "provider_429": "AI 服务当前限流，请稍后重试。",
        "provider_502": "AI 中转站暂时不可用，已保留原始文字。",
        "provider_timeout": "AI 中转站响应超时，已保留原始文字。",
        "provider_transport": "无法连接 AI 中转站，已保留原始文字。",
        "correction_disabled_by_setting": "本段未开启大模型校对，已保留识别文字。",
        "correction_usage_record_failed": "AI 已返回校对结果，但本地用量记录未确认，已保留识别原文。",
        "correction_terminology_changed_after_response": "校对期间已确认术语发生变化，已保留识别原文。",
        "correction_post_response_failed": "AI 已返回，本地校对结果未能安全保存，已保留识别原文。",
        "ConnectionError": "无法连接 AI 服务，请检查网络后重试。",
        "TimeoutError": "AI 服务响应超时，请重试。",
        "deadline_exceeded": "任务等待时间过长，已停止本轮处理。",
        "meeting_ended": "会议已结束，未开始的实时教练任务已停止。",
        "discussion_evidence_revised": "校对已更新原文，旧版本理解已取消，等待核对新版本。",
        "discussion_sources_changed": "资料来源已更新，旧版本分析已取消。",
        "discussion_basis_changed": "讨论依据已更新，旧版本分析已取消。",
        "discussion_topic_changed": "当前话题已变化，旧话题分析已取消。",
        "discussion_constraints_changed": "讨论条件已更新，旧版本分析已取消。",
        "discussion_attention_changed": "当前讨论重点已更新，旧建议已取消，等待新的参与机会。",
        "discussion_coalesced": "已有较新分析接替，本轮后台任务已合并。",
        "preempted_by_user_request": "正在优先处理你的主动请求，本轮后台分析已取消。",
        "job_failed": "本轮 AI 处理失败，原始录音和文字已保留。",
        "post_meeting_source_missing": "会议识别素材缺失，请确认已保存识别文字后再试。",
        "post_meeting_source_ineligible": "当前会议来源不满足整理条件，原文已保留。",
        "post_meeting_provider_ineligible": "当前 AI 配置不支持正式整理，请修改配置后再试。",
        "post_meeting_provider_auth_invalid": "AI 服务拒绝身份验证，请修改配置后再试。",
        "post_meeting_provider_unavailable": "AI 服务暂时不可用，请稍后重试。",
        "post_meeting_request_invalid": "本轮整理请求无法执行，请核对会议素材和 AI 配置后再试。",
    }
    if error_class == "correction_not_evaluated":
        return "校对任务已结束，此段尚未取得有效校对结果，已保留原文，可重新校对。"
    if error_class.startswith("intelligence_validation_"):
        return "AI 返回内容未通过证据校验，未写入会议事实。"
    if error_class in {
        "correction_batch_mapping_invalid", "correction_empty_text", "correction_batch_marker_in_text",
        "correction_empty_semantic_text", "correction_length_ratio_out_of_bounds", "correction_meeting_fact_changed",
        "correction_speech_mode_changed", "correction_text_similarity_too_low", "correction_result_rejected",
    }:
        return "精修结果未通过原意与事实校验，已保留原稿，可核对后重试。"
    return messages.get(error_class, "本轮 AI 处理失败，可重试。")



def _positive_int_or_error(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise IntelligenceProjectionError(f"{field} must be a positive integer")
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise IntelligenceProjectionError(f"{field} must be a positive integer") from exc
    if normalized <= 0:
        raise IntelligenceProjectionError(f"{field} must be a positive integer")
    return normalized



def _normalized_realtime_provider_attempt_token(value: Any) -> str | None:
    """Normalize the opaque token that fences one reservation attempt."""

    normalized = str(value or "").strip()
    if not normalized:
        return None
    if len(normalized) > 256:
        raise ValueError("attempt_token must be at most 256 characters")
    return normalized


def _normalized_realtime_provider_attempt_generation(value: Any) -> int | None:
    """Normalize a persisted reservation generation without accepting bools."""

    if value is None or isinstance(value, bool):
        return None
    try:
        normalized = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return normalized if normalized > 0 else None
