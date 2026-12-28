from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from meeting_copilot_web_mvp import audio_assets


class MeetingAudioMixin:
    def _default_meeting_audio_sources(self, recordings: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ready = [recording for recording in recordings if recording["status"] == "ready"]
        if not ready:
            return []
        default_track = (
            "microphone"
            if any(recording["track_id"] == "microphone" for recording in ready)
            else str(ready[0]["track_id"])
        )
        return sorted(
            (recording for recording in ready if recording["track_id"] == default_track),
            key=lambda recording: int(recording["epoch"]),
        )

    def _expected_meeting_audio_tracks(
        self,
        meeting_id: str,
        recordings: list[dict[str, Any]],
    ) -> list[str]:
        preparation = (
            self.meeting_preparation_store.get(meeting_id) if self.meeting_preparation_store is not None else None
        )
        expected = {
            "microphone": ["microphone"],
            "system_audio": ["system_audio"],
            "dual_track": ["microphone", "system_audio"],
        }.get(str(getattr(preparation, "input_source", "") or ""))
        if expected is not None:
            return expected
        return sorted(
            {
                str(recording["track_id"])
                for recording in recordings
                if str(recording.get("track_id") or "") in {"microphone", "system_audio"}
            }
        )

    def _resolve_meeting_audio_asset(
        self,
        meeting_id: str,
        recordings: list[dict[str, Any]],
    ) -> tuple[Path, dict[str, Any] | None]:
        if self.data_dir_path is None:
            raise ValueError("meeting audio storage is unavailable")
        sources = self._default_meeting_audio_sources(recordings)
        if not sources:
            return audio_assets.safe_audio_path(
                self.data_dir_path,
                f"audio_assets/{meeting_id}/audio.wav",
            ), None
        if len(sources) == 1:
            return audio_assets.safe_audio_path(
                self.data_dir_path,
                str(sources[0]["output_relative_path"]),
            ), None
        with self._recording_asset_lock(meeting_id):
            continuous = audio_assets.derive_local_continuous_wav_asset(
                data_dir=self.data_dir_path,
                meeting_id=meeting_id,
                track_id=str(sources[0]["track_id"]),
                sources=sources,
            )
        return audio_assets.audio_io_path(
            audio_assets.safe_audio_path(
                self.data_dir_path,
                str(continuous["relative_path"]),
            )
        ), continuous

    def _meeting_audio_duration_ms(
        self,
        recordings: list[dict[str, Any]],
        chunks: list[dict[str, Any]],
    ) -> int:
        if not recordings:
            return sum(int(chunk["duration_ms"]) for chunk in chunks)
        duration_by_track: dict[str, int] = {}
        for recording in recordings:
            track_id = str(recording["track_id"])
            duration_by_track[track_id] = duration_by_track.get(track_id, 0) + max(
                0,
                int(recording.get("duration_ms") or 0),
            )
        return max(duration_by_track.values(), default=0)

    def get_v2_meeting_audio_content(self, meeting_id: str) -> FileResponse:
        persistence = self._require_v2_persistence()
        if not persistence.meeting_exists(meeting_id):
            raise HTTPException(status_code=404, detail=f"meeting not found: {meeting_id}")
        if self.data_dir_path is None:
            raise HTTPException(status_code=404, detail="meeting audio is unavailable")
        recordings = persistence.list_recording_sessions(meeting_id)
        if recordings and not self._default_meeting_audio_sources(recordings):
            raise HTTPException(status_code=409, detail="meeting audio is still being assembled")
        try:
            path, _continuous_asset = self._resolve_meeting_audio_asset(meeting_id, recordings)
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "continuous_audio_derivation_failed"},
            ) from exc
        if not path.is_file() or path.is_symlink():
            raise HTTPException(status_code=404, detail="meeting audio is not assembled yet")
        return FileResponse(
            path,
            media_type="audio/wav",
            filename=f"{meeting_id}.wav",
            content_disposition_type="inline",
        )

    def get_v2_meeting_track_audio_content(
        self,
        meeting_id: str,
        track_id: Literal["microphone", "system_audio"],
        epoch: int = Query(default=0, ge=0),
    ) -> FileResponse:
        persistence = self._require_v2_persistence()
        if self.data_dir_path is None:
            raise HTTPException(status_code=404, detail="meeting audio is unavailable")
        try:
            recording = persistence.get_recording_session(
                meeting_id,
                track=track_id,
                epoch=epoch,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if recording["status"] != "ready":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "audio_track_not_ready",
                    "track_id": track_id,
                    "epoch": epoch,
                    "status": recording["status"],
                    "error_class": recording["error_class"],
                },
            )
        path = audio_assets.safe_audio_path(
            self.data_dir_path,
            str(recording["output_relative_path"]),
        )
        if not path.is_file() or path.is_symlink():
            raise HTTPException(status_code=404, detail="track audio asset is missing")
        return FileResponse(
            path,
            media_type="audio/wav",
            filename=f"{meeting_id}-{track_id}-epoch-{epoch}.wav",
            content_disposition_type="inline",
        )

    def get_v2_meeting_mixed_audio_content(self, meeting_id: str, asset_id: str) -> FileResponse:
        persistence = self._require_v2_persistence()
        if self.data_dir_path is None:
            raise HTTPException(status_code=404, detail="meeting audio is unavailable")
        try:
            asset = persistence.get_recording_derivation(meeting_id, asset_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if asset["status"] != "ready":
            raise HTTPException(status_code=409, detail="mixed audio is not ready")
        path = audio_assets.safe_audio_path(
            self.data_dir_path,
            str(asset["output_relative_path"]),
        )
        if not path.is_file() or path.is_symlink():
            raise HTTPException(status_code=404, detail="mixed audio asset is missing")
        return FileResponse(
            path,
            media_type="audio/wav",
            filename=f"{meeting_id}-mixed.wav",
            content_disposition_type="inline",
        )

    def register_meeting_audio(self, router: APIRouter) -> None:
        router.get("/v2/meetings/{meeting_id}/audio")(self.get_v2_meeting_audio)
        router.get("/v2/meetings/{meeting_id}/audio/content")(self.get_v2_meeting_audio_content)
        router.get("/v2/meetings/{meeting_id}/audio/tracks/{track_id}/content")(self.get_v2_meeting_track_audio_content)
        router.post("/v2/meetings/{meeting_id}/audio/mixed", status_code=201)(self.create_v2_meeting_mixed_audio)
        router.get("/v2/meetings/{meeting_id}/audio/mixed/{asset_id}/content")(self.get_v2_meeting_mixed_audio_content)
