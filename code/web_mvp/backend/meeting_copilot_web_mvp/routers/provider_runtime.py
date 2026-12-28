from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from meeting_copilot_web_mvp import asr_refiner, asr_stream
from meeting_copilot_web_mvp.correction_capability import correction_capability
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller
from meeting_copilot_web_mvp.meeting_preparation import normalize_correction_mode

from ..asr.engine_lifecycle import EngineBusy
from ..asr.engine_registry import EngineError, legacy_funasr_visible
from .models import mount_models


class ProviderRuntimeMixin:
    def asr_runtime_status(self) -> dict[str, Any]:
        engine = self.engine_status()
        return {
            "schema_version": "asr_runtime_status.v1",
            "lazy_loading": True,
            "engine": engine,
            "legacy_funasr_visible": engine["legacy_funasr_visible"],
            "realtime_available": engine["status"] != "failed",
            "resident_enabled": asr_stream._funasr_resident_enabled(),
            "resident": self.engines.resident() or asr_stream.funasr_resident_status(),
            "offline_refinement": {
                "capability": asr_refiner.refinement_capability(),
                "worker": asr_refiner.refiner_worker_status(),
            },
        }

    def get_correction_capability(
        self,
        correction_mode: str = Query(default="local_and_llm"),
        meeting_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        try:
            selected = (
                self._meeting_correction_mode(meeting_id)
                if meeting_id is not None
                else normalize_correction_mode(correction_mode)
            )
        except ValueError as exc:
            raise HTTPException(422, detail=str(exc)) from exc
        result = correction_capability(
            correction_mode=selected, llm_enabled=bool(self._current_settings()["asr"]["l2_correction_enabled"])
        )
        return {
            **result,
            "meeting_id": meeting_id,
            "mode_source": "meeting_preparation" if meeting_id is not None else "request",
        }

    def degradation_status(self) -> dict[str, Any]:
        return get_degradation_controller().to_status_dict()

    def engine_status(self) -> dict[str, Any]:
        return {**self.engines.status(), "legacy_funasr_visible": legacy_funasr_visible()}

    def _change_engine(self, operation, *args) -> dict[str, Any]:
        try:
            return {**operation(*args), "legacy_funasr_visible": legacy_funasr_visible()}
        except EngineBusy as exc:
            raise HTTPException(409, detail={"message": str(exc)}) from None
        except EngineError as exc:
            raise HTTPException(503, detail={"message": str(exc)}) from None

    def prepare_engine(self) -> dict[str, Any]:
        return self._change_engine(self.engines.prepare)

    def release_engine(self) -> dict[str, Any]:
        return self._change_engine(self.engines.release)

    def select_engine(self, payload: dict[str, str]) -> dict[str, Any]:
        return self._change_engine(self.engines.select, payload.get("engine"))

    def register_provider_runtime(self, router: APIRouter) -> None:
        mount_models(self)
        router.get("/providers/asr/engine")(self.engine_status)
        router.post("/providers/asr/engine/prepare")(self.prepare_engine)
        router.post("/providers/asr/engine/release")(self.release_engine)
        router.put("/providers/asr/engine")(self.select_engine)
        router.get("/providers/asr/runtime")(self.asr_runtime_status)
        router.get("/providers/asr/correction-capability")(self.get_correction_capability)
        router.post("/providers/asr/prewarm")(self.prewarm_asr_refiner)
        router.get("/degradation/status")(self.degradation_status)
        router.post("/providers/llm/probe")(self.probe_llm_provider)
