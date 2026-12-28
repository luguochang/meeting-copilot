from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Any
from urllib.parse import quote

from fastapi import Response

from meeting_copilot_web_mvp.v2_persistence import V2Persistence

from .app_constants import (
    V2_EXPORT_FILENAME_SEPARATOR_PATTERN,
    V2_EXPORT_FILENAME_UNSAFE_PATTERN,
    V2_EXPORT_TIMEZONE,
)


def _v2_export_filename_component(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or ""))
    normalized = "".join(
        "-" if unicodedata.category(character).startswith("C") else character for character in normalized
    )
    normalized = V2_EXPORT_FILENAME_UNSAFE_PATTERN.sub("-", normalized)
    normalized = V2_EXPORT_FILENAME_SEPARATOR_PATTERN.sub("-", normalized).strip("-")
    return normalized[:96].rstrip("-") or "meeting"


def _v2_export_date(meeting: dict[str, Any]) -> str:
    for field in ("started_at_ms", "created_at_ms"):
        try:
            milliseconds = max(0, int(meeting.get(field)))
            return datetime.fromtimestamp(
                milliseconds / 1_000,
                tz=V2_EXPORT_TIMEZONE,
            ).strftime("%Y-%m-%d")
        except (OSError, OverflowError, TypeError, ValueError):
            continue
    return "1970-01-01"


def _v2_export_content_disposition(
    meeting: dict[str, Any],
    *,
    extension: str,
) -> str:
    title = _v2_export_filename_component(meeting.get("title"))
    date = _v2_export_date(meeting)
    filename = f"{title}-{date}.{extension}"
    ascii_title = (
        re.sub(
            r"[^A-Za-z0-9_-]+",
            "-",
            title.encode("ascii", "ignore").decode("ascii"),
        ).strip("-")
        or "meeting"
    )
    ascii_filename = f"{ascii_title}-{date}.{extension}"
    return f"attachment; filename=\"{ascii_filename}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _v2_export_problem(error: str, message: str, *, retryable: bool) -> dict[str, Any]:
    return {
        "error": error,
        "message": message,
        "retryable": retryable,
    }


def _v2_validate_export_download_contract(
    content_disposition: str,
    *,
    extension: str,
    content: str | bytes,
) -> None:
    if not isinstance(content, (str, bytes)) or not content:
        raise ValueError("export content must be non-empty text or bytes")
    if not isinstance(content_disposition, str) or "\r" in content_disposition or "\n" in content_disposition:
        raise ValueError("invalid Content-Disposition header")
    match = re.search(r"filename\*=UTF-8''([^;]+)", content_disposition)
    if match is None:
        raise ValueError("Content-Disposition is missing its UTF-8 filename")
    from urllib.parse import unquote

    filename = unquote(match.group(1))
    if (
        not filename
        or filename.startswith(".")
        or ".." in filename
        or "/" in filename
        or "\\" in filename
        or V2_EXPORT_FILENAME_UNSAFE_PATTERN.search(filename)
        or not filename.endswith(f".{extension}")
    ):
        raise ValueError("Content-Disposition filename is unsafe")


def _v2_export_download_response(
    content: str | bytes,
    *,
    media_type: str,
    content_disposition: str,
    extension: str,
) -> Response:
    _v2_validate_export_download_contract(
        content_disposition,
        extension=extension,
        content=content,
    )
    return Response(
        content,
        media_type=media_type,
        headers={"Content-Disposition": content_disposition},
    )


def _v2_complete_transcript(persistence: V2Persistence, meeting_id: str) -> list[dict[str, Any]]:
    transcript: list[dict[str, Any]] = []
    after_seq = 0
    while True:
        page = persistence.list_transcript_segments(
            meeting_id,
            after_transcript_seq=after_seq,
            limit=1_000,
        )
        transcript.extend(page["segments"])
        if not page["has_more"]:
            from ..transcript_recovery_persistence import order_transcript_for_reading

            return order_transcript_for_reading(transcript)
        next_seq = int(page["next_after_transcript_seq"])
        if next_seq <= after_seq:
            raise RuntimeError("meeting export transcript cursor did not advance")
        after_seq = next_seq
