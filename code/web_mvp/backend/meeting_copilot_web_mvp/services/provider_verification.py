from __future__ import annotations

import time
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from meeting_copilot_web_mvp import asr_refiner, asr_resource_guard, llm_service, provider_config_runtime
from meeting_copilot_web_mvp.provider_transport import LOCAL_PROXY_FAILURE, local_proxy_connect_failed
from meeting_copilot_web_mvp.realtime_provider_circuit import classify_realtime_provider_failure

from .app_constants import REALTIME_PROVIDER_CIRCUIT_SCOPES, _log
from .provider_policy import (
    _elapsed_milliseconds,
    _mark_provider_probe_succeeded,
    _provider_probe_result_with_readiness,
    _realtime_provider_identity,
    _realtime_retry_after_ms,
)


class ProviderVerificationMixin:
    def prewarm_asr_refiner(self, request: Request) -> dict[str, Any]:
        """Explicitly restore the configured offline refiner for local replay.

        The refiner may be unloaded after a long idle period even when the
        policy is ``prewarm``. This endpoint is deliberately local-only and
        verification-gated so a replay harness can restore the declared
        runtime contract without exposing a remote process-control API.
        """

        self._require_local_refiner_verification(request)

        policy = asr_refiner.realtime_refiner_policy()
        if not bool(policy.get("prewarm_enabled")):
            raise HTTPException(
                status_code=409,
                detail={
                    "ok": False,
                    "error": "refiner_prewarm_disabled",
                    "message": "当前 ASR 精修策略未启用预热",
                    "policy": policy,
                },
            )
        capability = asr_refiner.refinement_capability()
        if capability.get("status") != "ready":
            raise HTTPException(
                status_code=503,
                detail={
                    "ok": False,
                    "error": "refiner_unavailable",
                    "message": "离线 ASR 精修组件不可用",
                },
            )
        try:
            started = bool(asr_refiner.prewarm_refiner_worker(retry_failed=True))
        except Exception as exc:  # pragma: no cover - defensive process boundary
            _log.warning("asr.refiner.prewarm.failed", error_type=type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail={
                    "ok": False,
                    "error": "refiner_prewarm_failed",
                    "message": "离线 ASR 精修进程启动失败",
                },
            ) from None
        worker = self._require_healthy_refiner_worker(started)
        return {
            "ok": True,
            "started": started,
            "policy": policy,
            "worker": worker,
        }

    def _require_local_refiner_verification(self, request):
        verification_header = request.headers.get("x-meeting-copilot-verification")
        origin = request.headers.get("origin")
        origin_host = str(urlsplit(origin).hostname or "") if origin else ""
        if verification_header != "1" or origin_host not in {"127.0.0.1", "localhost", "::1", ""}:
            raise HTTPException(
                status_code=403,
                detail={
                    "ok": False,
                    "error": "local_verification_required",
                    "message": "需要本地验证头",
                },
            )

    def _require_healthy_refiner_worker(self, started):
        worker = asr_refiner.refiner_worker_status()
        healthy = all(bool(worker.get(field)) for field in ("spawned", "process_running", "process_ready"))
        if not healthy:
            code = worker.get("last_error_code")
            code = code if isinstance(code, str) else None
            diagnostic_messages = {
                **asr_resource_guard.RESOURCE_ERROR_MESSAGES,
                "worker_out_of_memory": "离线 ASR 精修模型因本机内存不足未能加载；释放内存后可明确重试，当前不能用于精修。",
                "worker_dependency_load_failed": "离线 ASR 精修模型的本地运行组件加载失败；修复组件后可明确重试。",
                "worker_dependency_unavailable": "离线 ASR 精修模型缺少本地运行组件；补齐组件后可明确重试。",
                "worker_model_file_missing": "离线 ASR 精修模型文件缺失，请补齐本地模型后重试。",
                "worker_model_file_unreadable": "离线 ASR 精修模型文件不可读，请检查文件权限后重试。",
                "worker_checkpoint_load_failed": "离线 ASR 精修模型检查点加载失败，请检查模型完整性后重试。",
                "worker_model_load_failed": "离线 ASR 精修模型或参数不兼容，请检查本地模型配置后重试。",
                "worker_start_timeout": "离线 ASR 精修模型启动超时；本次已停止加载，可明确重试。",
                "worker_spawn_failed": "离线 ASR 精修进程无法创建；检查本地运行环境后可明确重试。",
                "worker_exited_before_ready": "离线 ASR 精修进程在模型就绪前退出，可检查运行环境后明确重试。",
                "worker_exited": "离线 ASR 精修进程已退出，当前不可用，可明确重试。",
                "worker_write_failed": "离线 ASR 精修进程连接已中断，当前不可用，可明确重试。",
                "worker_timeout": "离线 ASR 精修进程处理超时，当前不可用，可明确重试。",
            }
            raise HTTPException(
                status_code=503,
                detail={
                    "ok": False,
                    "error": "refiner_not_ready",
                    "message": diagnostic_messages.get(code, "离线 ASR 精修进程未达到 ready 状态"),
                    "started": started,
                    "error_code": code if code in diagnostic_messages else None,
                    "last_exit_code": worker.get("last_exit_code"),
                    "recovery_required": worker.get("recovery_required") is True,
                },
            )
        return worker

    def probe_llm_provider(self, request: Request, scope: Literal["pi_tool_call", "text"] = "pi_tool_call") -> dict[str, Any]:
        self._require_local_probe_verification(request)
        config = self._require_probe_configuration()
        realtime_provider_identities: dict[str, tuple[str, ...]] = {}
        text_key = self._text_probe_key(config)
        lane_lease = self.llm_lane_locks.try_acquire("provider_probe", "probe")
        if lane_lease is None:
            raise HTTPException(
                status_code=409,
                detail={
                    "ok": False,
                    "error": "llm_probe_in_flight",
                    "message": "LLM探测正在进行中，请稍后重试",
                },
            )
        if scope == "pi_tool_call":
            provider_config_runtime.mark_probe_started(config)
        try:
            now = time.monotonic()
            self._enforce_llm_budget("provider_probe", purpose="provider_probe", config=config)
            if scope == "text":
                if (self.text_probe_cache.get("key") == text_key and self.text_probe_cache.get("status") == "succeeded"
                        and now < self.text_probe_cache["expires"]):
                    return {"ok": True, **self.text_probe_cache["result"], "cached": True}
                self.text_probe_cache.update(key=text_key, status="probing")
                result = llm_service.probe_text_gateway(config)
                self._record_llm_usage("provider_probe", purpose="provider_probe", config=config, usage=result["usage"])
                self.text_probe_cache.update(status="succeeded", result=result, expires=now + 60.0)
                return {"ok": True, **result}
            # Only a verified tool response can close a circuit for the realtime model.
            probe_config = llm_service.realtime_config(config)
            realtime_provider_identities = {
                lane: _realtime_provider_identity(probe_config, scope=lane)
                for lane in REALTIME_PROVIDER_CIRCUIT_SCOPES
            }
            cache_key = (*realtime_provider_identities["pi_realtime"], str(llm_service.runtime_config_generation()))
            circuits_before_probe = {
                scope: self.realtime_provider_circuits[scope].snapshot(identity)
                for scope, identity in realtime_provider_identities.items()
            }
            circuit_before_probe = circuits_before_probe["pi_realtime"]
            early_result = self._cached_realtime_probe_result(
                cache_key, now, circuits_before_probe, circuit_before_probe, config,
            )
            if early_result is not None:
                return early_result
            return self._run_realtime_provider_probe(
                probe_config, realtime_provider_identities, cache_key, now, config,
            )
        except Exception as exc:
            self._record_provider_probe_error(scope, text_key, config, exc, realtime_provider_identities)
        finally:
            lane_lease.release()

    def _require_local_probe_verification(self, request):
        verification_header = request.headers.get("x-meeting-copilot-verification")
        origin = request.headers.get("origin")
        origin_host = str(urlsplit(origin).hostname or "") if origin else ""

        is_local_origin = origin_host in {"127.0.0.1", "localhost", "::1", ""}
        if verification_header != "1" or not is_local_origin:
            raise HTTPException(
                status_code=403,
                detail={
                    "ok": False,
                    "error": "local_verification_required",
                    "message": "需要本地验证头",
                },
            )

    def _require_probe_configuration(self):
        config = llm_service.LlmConfig.from_env()
        if config is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "ok": False,
                    "error": "llm_not_configured",
                    "message": "LLM未配置，请设置环境变量",
                },
            )
        if config.is_mock:
            raise HTTPException(
                status_code=409,
                detail={
                    "ok": False,
                    "error": "mock_llm_not_accepted",
                    "message": "Mock LLM不被接受，请使用真实LLM配置",
                },
            )
        return config

    def _cached_realtime_probe_result(
        self,
        cache_key,
        now,
        circuits_before_probe,
        circuit_before_probe,
        config,
    ):
        if (
            self.provider_probe_cache.get("key") == cache_key
            and float(self.provider_probe_cache.get("expires_at_monotonic") or 0.0) > now
            and isinstance(self.provider_probe_cache.get("result"), dict)
            and all(
                snapshot.state == "closed" and snapshot.failure_count == 0
                for snapshot in circuits_before_probe.values()
            )
            and self.provider_probe_cache.get("circuit_identity_generation") == circuit_before_probe.identity_generation
        ):
            cached_result = dict(self.provider_probe_cache["result"])
            cached_result["ok"] = True
            cached_result["cached"] = True
            _mark_provider_probe_succeeded(config, cached_result)
            return cached_result
        return None

    def _run_realtime_provider_probe(
        self,
        probe_config,
        realtime_provider_identities,
        cache_key,
        now,
        config,
    ):
        probe_started_at_ns = time.monotonic_ns()
        result = _provider_probe_result_with_readiness(
            llm_service.probe_gateway(probe_config),
            fallback_latency_ms=_elapsed_milliseconds(probe_started_at_ns),
        )
        self._record_llm_usage(
            "provider_probe",
            purpose="provider_probe",
            config=probe_config,
            usage=dict(result.get("usage") or {}),
        )
        circuits_after_probe = {
            scope: self.realtime_provider_circuits[scope].record_probe_success(identity)
            for scope, identity in realtime_provider_identities.items()
        }
        circuit_after_probe = circuits_after_probe["pi_realtime"]
        self.provider_probe_cache.update(
            {
                "key": cache_key,
                "expires_at_monotonic": now + 60.0,
                "result": dict(result),
                "circuit_identity_generation": circuit_after_probe.identity_generation,
            }
        )
        _mark_provider_probe_succeeded(config, result)
        return {
            "ok": True,
            **result,
        }

    def _record_provider_probe_error(self, scope, text_key, config, exc, realtime_provider_identities):
        if scope == "text":
            self.text_probe_cache.update(key=text_key, status="failed")
        else:
            provider_config_runtime.mark_probe_failed(config)
        if isinstance(exc, HTTPException):
            raise
        failure_class = classify_realtime_provider_failure(exc)
        if failure_class is not None and scope == "pi_tool_call":
            for scope, identity in realtime_provider_identities.items():
                self.realtime_provider_circuits[scope].record_probe_failure(
                    identity,
                    failure_class,
                    retry_after_ms=_realtime_retry_after_ms(exc),
                )
        status_code = getattr(exc, "status_code", None)
        provider_code = getattr(exc, "provider_code", None)
        _log.warning(
            "llm.probe.failed",
            error_type=type(exc).__name__,
            status_code=status_code if isinstance(status_code, int) else None,
            provider_code=provider_code if isinstance(provider_code, str) else None,
        )
        message = (
            LOCAL_PROXY_FAILURE if local_proxy_connect_failed(exc, config.base_url)
            else llm_service.provider_failure_message(exc)
        )
        raise HTTPException(
            status_code=502,
            detail={
                "ok": False,
                "error": "llm_probe_failed",
                "error_type": type(exc).__name__,
                "message": message,
            },
        ) from None
