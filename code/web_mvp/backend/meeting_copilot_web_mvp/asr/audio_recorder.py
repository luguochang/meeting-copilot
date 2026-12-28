"""Recording lifecycle shared by recognition and recording-only sessions."""

from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import wave

from .capture_receipt import CaptureReceipt

from meeting_copilot_web_mvp.audio_assets import RealtimeWavAssetWriter
from meeting_copilot_web_mvp.native_pcm_protocol import NativePcmFrame

from .capture import _native_pcm_event_identity


class RecordingSealError(RuntimeError):
    """The final recording ledger could not be acknowledged."""


class AudioRecorder:
    """Manage one WAV writer and its commit callbacks, independent of recognition.

    RealtimeWavAssetWriter owns chunk order, sample counts and duration. The
    session selects when to write and whether sealing was interrupted.
    """

    def _setup_writer(self) -> RealtimeWavAssetWriter:
        with self.audio_asset_lock if self.audio_asset_lock is not None else nullcontext():
            if self.on_audio_recording_started is not None:
                self.on_audio_recording_started(
                    {
                        "session_id": self.session_id,
                        "source_type": self.source_type,
                        "sample_rate_hz": 16_000,
                        "track_id": self.native_track_id,
                        "epoch": int(self.native_capture_epoch or 0),
                    }
                )
            self.receipt = CaptureReceipt(self.on_audio_chunk_committed)
            writer = RealtimeWavAssetWriter(
                data_dir=self.audio_asset_data_dir,
                session_id=self.session_id,
                source_type=self.source_type,
                track_id=self.native_track_id,
                epoch=int(self.native_capture_epoch or 0),
                on_chunk_committed=self.receipt.chunk_committed,
                authorize_chunk_commit=self.authorize_audio_chunk_commit,
            )

            self.receipt.begin()
            return writer

    async def _report_failed_seal(self):
        try:
            await self.websocket.send_text(json.dumps({
                "event_type": "provider_error", **self.audio_asset["capture_receipt"],
                "error_code": "recording_seal_failed", "recoverable": True,
                "message": "录音保存未确认，请检查磁盘空间，并回放核对已保存的录音。",
            }, ensure_ascii=False))
        except Exception:
            # The terminal socket may already have gone away.
            pass

    def _seal_writer(self, writer, interrupted):
        try:
            return self._flush_writer(writer, interrupted)
        except Exception as exc:
            self.audio_asset = self.receipt.seal_failure()
            writer.discard()
            raise RecordingSealError("recording seal failed") from exc

    def _flush_writer(self, writer, interrupted):
        if self.on_audio_recording_sealed is None:
            asset = writer.close()
            # Legacy writers assemble synchronously but omit the frame count.
            with wave.open(str(Path(self.audio_asset_data_dir) / asset["relative_path"]), "rb") as wav:
                asset["sample_count"] = wav.getnframes()
                asset["duration_ms"] = round(wav.getnframes() * 1000 / wav.getframerate())
            return self.receipt.seal(asset, interrupted)
        asset = self.receipt.seal(writer.seal(), interrupted)
        self.on_audio_recording_sealed({**asset, "interrupted": interrupted})
        return asset

    def _close_audio_writer(self, *, interrupted: bool = False) -> None:

        if self.audio_writer is None:
            return
        try:
            self.audio_asset = self._seal_writer(self.audio_writer, interrupted)
        finally:
            self.audio_writer = None

    def _record_audio_payload(
        self,
        payload: bytes,
        *,
        native_frame: NativePcmFrame | None,
    ) -> None:
        if self.audio_writer is not None:
            self.receipt.accept(payload, native_frame)
            self.audio_writer.write_float32_pcm(
                payload,
                source_frame=_native_pcm_event_identity(native_frame) or None,
            )
