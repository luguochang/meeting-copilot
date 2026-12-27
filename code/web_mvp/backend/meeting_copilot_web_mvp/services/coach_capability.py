from __future__ import annotations

from typing import Any, Mapping


def _coach_runtime_capability(
    *,
    enabled: bool,
    provider_configured: bool,
    active: bool,
    capture_active: bool = True,
    requested_runtime: str,
    latest_job: Mapping[str, Any] | None,
    disabled_reason: str | None = None,
) -> dict[str, Any]:
    """Project the last coach loop into a compact, user-visible runtime status."""

    requested = "pi" if str(requested_runtime).strip().lower() == "pi" else "direct"
    if not enabled:
        automatic_only = disabled_reason == "disabled_by_meeting_policy"
        return {
            "state": "paused",
            "label": "自动建议已关闭" if automatic_only else "实时教练已关闭",
            "detail": "仍可主动提问、比较方案或组织回应；结果以本次任务状态为准。" if automatic_only else None,
            **({"reason": "disabled_by_meeting_policy" if automatic_only else "disabled_by_setting"} if disabled_reason is not None else {}),
        }
    if not provider_configured:
        return {
            "state": "offline",
            "label": "Pi 教练等待模型",
            "detail": "本地实时提示仍可用，录音和转写继续运行",
        }
    if active:
        return {
            "state": "busy",
            "label": "Pi 教练正在检查" if requested == "pi" else "实时教练正在检查",
            "detail": "问题、承诺、目标、口径、表达清晰和介入价值",
        }

    output = latest_job.get("output") if isinstance(latest_job, Mapping) else None
    coach = output.get("coach") if isinstance(output, Mapping) else None
    if not isinstance(coach, Mapping):
        if not capture_active:
            return {
                "state": "idle",
                "label": "Pi 教练等待录音" if requested == "pi" else "实时教练等待录音",
                "detail": "当前没有录音输入；开始录音后才会检查新的会议文字，已有建议仍保留。",
            }
        return {
            "state": "idle",
            "label": "Pi 教练监听中" if requested == "pi" else "实时教练监听中",
            "detail": "等待下一段稳定对话",
        }

    if output.get("transport_mode") == "automatic_coach_policy_suppressed" or coach.get("status") == "suppressed":
        return {"state": "idle", "label": "本轮无新介入",
                "detail": "自动教练遵循本场频率和有效来源限制；已有回答与建议仍保留。"}
    if output.get("transport_mode") == "local_lifecycle_resolution":
        return {"state": "idle", "label": "原提醒已由新证据关闭",
                "detail": "新内容已回应原提醒，本轮未调用模型。"}

    return _coach_delivery_status(coach, requested, capture_active)


def _coach_delivery_status(coach, requested, capture_active):
    failure_reason = " ".join(
        str(coach.get(key) or "")
        for key in ("fallback_reason", "status_reason", "fallback_error_code")
    )
    provider_failed = coach.get("status") in {
        "timed_out", "failed", "provider_error", "invalid_output"
    } or any(
        marker in failure_reason
        for marker in ("timeout", "circuit_open", "provider_temporarily_unavailable", "runtime_unavailable")
    )
    if coach.get("runtime_used") != "direct" and provider_failed:
        return {
            "state": "error",
            "label": "Pi 补充暂不可用",
            "detail": "本轮 Pi 补充未完成，已有回答和会议文字仍保留；后续新内容会再次尝试。",
            "decision": None,
            "error_class": str(coach.get("fallback_error_code") or coach.get("status_reason") or "pi_provider_error"),
        }
    if not capture_active and str(coach.get("status") or "") not in {"intervention", "silent"}:
        return {
            "state": "idle",
            "label": "Pi 教练等待录音" if requested == "pi" else "实时教练等待录音",
            "detail": "当前没有录音输入；开始录音后才会检查新的会议文字，已有建议仍保留。",
        }

    runtime_used = str(coach.get("runtime_used") or "")
    fallback_error = str(coach.get("fallback_error_code") or "").strip()
    fallback_reason = str(coach.get("fallback_reason") or "").strip()
    if requested == "pi" and runtime_used == "direct":
        fallback_labels = {
            "provider_temporarily_unavailable": "上游模型暂时不可用",
            "provider_timeout": "上游模型响应超时",
            "runtime_unavailable": "Pi 运行组件不可用",
            "protocol_error": "Pi 通信协议异常",
        }
        return {
            "state": "paused",
            "label": "Pi 已回退普通模式",
            "detail": f"回退原因：{fallback_labels.get(fallback_reason, fallback_error or 'Pi runtime unavailable')}",
            "error_class": fallback_error or "pi_runtime_fallback",
        }

    return _coach_runtime_details(coach, requested, capture_active, runtime_used)


def _coach_runtime_details(coach, requested, capture_active, runtime_used):
    metrics = coach.get("agent_metrics") if isinstance(coach.get("agent_metrics"), Mapping) else {}
    checklist_ids = metrics.get("checklist_item_ids")
    checklist_count = len(checklist_ids) if isinstance(checklist_ids, list) else 0
    history_searches = max(0, int(metrics.get("history_searches") or 0))
    agent_turns = max(0, int(metrics.get("turns") or 0))
    tool_calls = max(0, int(metrics.get("tool_calls") or 0))
    usage = coach.get("usage") if isinstance(coach.get("usage"), Mapping) else metrics.get("usage")
    total_tokens = (
        max(0, int(usage.get("total_tokens") or 0))
        if isinstance(usage, Mapping)
        else 0
    )
    session_reused = metrics.get("session_reused") is True
    elapsed_ms = metrics.get("elapsed_ms") or metrics.get("decision_latency_ms")
    detail_parts = [
        f"本轮完成 {checklist_count} 项检查"
        if checklist_count
        else "本技能包关注 6 项检查"
    ]
    if agent_turns:
        detail_parts.append(f"{agent_turns} 轮 Agent")
    if tool_calls:
        detail_parts.append(f"{tool_calls} 次工具调用")
    if total_tokens:
        detail_parts.append(f"{total_tokens} tokens")
    if history_searches:
        detail_parts.append(f"检索历史 {history_searches} 次")
    if isinstance(elapsed_ms, (int, float)) and elapsed_ms > 0:
        detail_parts.append(f"响应约 {elapsed_ms / 1_000:.1f} 秒")
    decision = None
    if coach.get("status") in {"silent", "protected_silent", "timed_out", "failed", "stale", "not_triggered"}:
        decision_reason = str(coach.get("decision_reason") or "").strip()[:160]
        decision = "本轮结论：暂不打断" if coach.get("status") != "not_triggered" else "本轮未触发教练"
        if decision_reason:
            decision = f"{decision}，{decision_reason}"
    detail_parts.append("已延续会议上下文" if session_reused else "已建立会议上下文")
    if not capture_active:
        detail_parts.append("当前没有录音输入，开始录音后继续检查新内容")
    return {
        "state": "active",
        "label": (
            "Pi 教练已分析正文"
            if requested == "pi" and not capture_active and runtime_used == "pi"
            else "Pi 教练监听中"
            if runtime_used == "pi"
            else "实时教练监听中"
        ),
        "detail": " · ".join(detail_parts),
        "decision": decision,
    }
