"""Ordered PyTorch resident for meetings where the online text may be the only pass.

The legacy preview queue intentionally invalidates pending audio on FLUSH. Here
the bounded host queue and the pipe provide backpressure. Read the next control
only after consuming all preceding PCM, including a cold-start replay.
"""
from __future__ import annotations

import contextlib
import sys
import time

import funasr_stream_worker as protocol


class OrderedRecognizer:
    def __init__(self, args, model, np_module):
        self.args = args
        self.model = model
        self.np = np_module
        self.words = tuple(args.hotwords.split())
        self.state = None

    def dispatch(self, command):
        sid = command.session_id
        if command.command == "start_session":
            if self.state is not None:
                raise protocol.ResidentProtocolError("concurrent_session", session_id=sid)
            words = protocol._merge_hotwords(self.words, command.hotwords)
            self.state = protocol.SessionState(session_id=sid, hotwords=words)
            protocol._emit_session_started(sid)
            return
        state = self.state
        if state is None:
            raise protocol.ResidentProtocolError("no_active_session", session_id=sid)
        if sid != state.session_id:
            raise protocol.ResidentProtocolError("session_mismatch", session_id=sid)
        if command.command == "audio":
            state.input_samples += len(command.pcm_bytes) // 4
            state.audio_buffer.extend(protocol._trim_preview_leading_silence(
                np_module=self.np, state=state, pcm_bytes=command.pcm_bytes,
            ))
            self.decode(flush=False)
        elif command.command == "flush_utterance":
            self.boundary(command.boundary_id)
        elif command.command in ("end_session", "abort_session"):
            self.finish(command.command == "abort_session")
        else:
            raise protocol.ResidentProtocolError("unknown_command", session_id=sid)

    def decode(self, *, flush):
        return protocol._process_resident_audio(
            model=self.model, np_module=self.np, args=self.args,
            hotwords=list(self.state.hotwords), state=self.state, flush=flush,
        )

    def boundary(self, token):
        state = self.state
        previous = state.completed_boundaries
        if token in previous:
            protocol._emit_utterance_boundary_complete(
                session_id=state.session_id, boundary_id=token,
                utterance_index=previous[token], duplicate=True,
            )
            return
        started = time.monotonic()
        silent = self.decode(flush=True)
        previous[token] = state.utterance_index
        if len(previous) > 128:
            previous.pop(next(iter(previous)))
        protocol._reset_resident_utterance(state)
        protocol._emit_utterance_boundary_complete(
            session_id=state.session_id, boundary_id=token, utterance_index=previous[token],
            duplicate=False, drain_ms=round((time.monotonic() - started) * 1000, 2),
            skipped_silence_bytes=silent, inference_calls=state.inference_calls,
            inference_max_ms=round(state.inference_max_s * 1000, 2),
        )

    def finish(self, abort):
        state = self.state
        if not abort:
            self.decode(flush=True)
        emitted = not abort and bool(state.latest_partial_text)
        if emitted:
            protocol._emit("final", state.latest_partial_text, state.utterance_index, session_id=state.session_id)
        protocol._emit_state_telemetry(state, elapsed_s=time.monotonic() - state.started_at)
        protocol._emit_session_terminal(
            "session_aborted" if abort else "session_ended", session_id=state.session_id,
            status="aborted" if abort else "completed", reason="abort_session" if abort else "end_session",
            final_emitted=emitted,
        )
        self.state = None

    def serve(self, stdin):
        while True:
            command = protocol.read_resident_command(stdin)
            if command is None or command.command == "shutdown":
                if self.state is not None:
                    reason = "unexpected_eof" if command is None else "shutdown_during_session"
                    raise protocol.ResidentProtocolError(reason, session_id=self.state.session_id)
                return
            self.dispatch(command)


def main():
    args = protocol.parse_args()
    with contextlib.redirect_stdout(sys.stderr):
        import numpy as np
        from funasr import AutoModel

        model = AutoModel(
            model=args.model, device="cpu", disable_update=True, chunk_size=args.chunk_size,
            encoder_chunk_look_back=args.encoder_chunk_look_back,
            decoder_chunk_look_back=args.decoder_chunk_look_back,
        )
        recognizer = OrderedRecognizer(args, model, np)
        protocol._emit_ready(resident=True, engine=args.engine)
        try:
            recognizer.serve(sys.stdin.buffer)
        except protocol.ResidentProtocolError as exc:
            protocol._emit_error(session_id=exc.session_id, error_code=exc.code)
            raise SystemExit(2) from None
        except protocol.ResidentInferenceError as exc:
            protocol._emit_error(session_id=exc.session_id, error_code="inference_failed")
            protocol._emit_session_terminal(
                "session_ended", session_id=exc.session_id, status="failed",
                reason="inference_failed", final_emitted=False,
            )
            raise SystemExit(3) from None


if __name__ == "__main__":
    main()
