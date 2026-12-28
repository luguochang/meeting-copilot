from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import replace
from typing import Any, Mapping

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.discussion_state_diagnostics import state_failure_output
from meeting_copilot_web_mvp.discussion_state_provider import NonStreamingStateProvider
from meeting_copilot_web_mvp.pipeline_trace import classify_pipeline_failure, observe_provider_timing
from meeting_copilot_web_mvp.realtime_intelligence import (
    MAX_CONTEXT_PARAGRAPHS,
    MAX_NEW_PARAGRAPHS,
    IntelligenceResponseValidationError,
    RealtimeIntelligenceRequest,
    build_llm_first_event_context,
    realtime_intelligence_batch_id,
    run_realtime_intelligence,
)
from meeting_copilot_web_mvp.v2_persistence import IntelligenceDeadlineExceeded, IntelligenceEvidenceSuperseded

from .export_download import _v2_complete_transcript


class _DiscussionStateExecution:
    raw_attention: Any
    lease: Any
    provider_task: Any
    failure_stage: str
    validation_phase: str | None
    actual_attempts: int
    observed_usage: Any
    paragraph_counts: dict[str, int]
    attempt_finished: bool


class _FrozenDiscussionRequest:
    metadata: dict[str, Any]
    requires_attention: bool
    meeting_id: str
    deadline: int
    frozen_segments: list[dict[str, Any]]
    frozen_by_id: dict[str, Any]
    fresh_segments: list[dict[str, Any]]
    request: Any
    config: Any


class DiscussionStateExecutionMixin:
    async def _default_v2_discussion_state_handler(self, job: dict[str, Any]) -> dict[str, Any]:
        """One background semantic read, with no Pi or correction projection."""
        from ..discussion_attention import (
            CURRENT_ATTENTION_OUTPUT_CONTRACT,
            STATE_ATTENTION_CONTRACT,
            parse_current_attention,
            split_state_attention_content,
        )
        discussion = _FrozenDiscussionRequest()
        execution = _DiscussionStateExecution()
        discussion.metadata = dict(job.get("request_context") or {})
        discussion.requires_attention = discussion.metadata.get("attention_contract") == STATE_ATTENTION_CONTRACT
        execution.raw_attention = None
        discussion.meeting_id = str(job["meeting_id"])
        discussion.deadline = int(job["deadline_at_ms"])
        execution.lease = None
        execution.provider_task = None
        execution.failure_stage = "request_prepare"
        execution.validation_phase = None
        execution.actual_attempts = 0
        execution.observed_usage = None
        execution.paragraph_counts = {"new": 0, "context": 0, "retrieval": 0}
        execution.attempt_finished = False

        finish_state_attempt = self._discussion_attempt_callback(execution, job)

        try:
            await self._acquire_discussion_state_lease(discussion, execution)
            self._freeze_discussion_state_request(discussion, job, execution)
            timeout_seconds = max(0.001, min(25.0, float(discussion.config.timeout_seconds), (discussion.deadline - time.time_ns() // 1_000_000) / 1_000))
            transport = NonStreamingStateProvider(base_url=discussion.config.base_url, api_key=discussion.config.api_key, model=discussion.config.model,
                client=self._provider_client_for_lane("general"), timeout_seconds=timeout_seconds, api_style=discussion.config.api_style)
            StateOnlyProvider = self._state_only_discussion_provider(
                discussion, STATE_ATTENTION_CONTRACT, CURRENT_ATTENTION_OUTPUT_CONTRACT, execution, job,
                transport, finish_state_attempt, split_state_attention_content,
            )
            self._start_discussion_state_request(discussion, execution, StateOnlyProvider)
            result = await self._await_discussion_state_result(execution, discussion)
            response, formal_context, applied = await self._commit_discussion_state_response(execution, discussion, parse_current_attention, job, result)
            return self._project_discussion_state_result(
                execution, discussion, applied, response, formal_context, result,
            )
        except Exception as error:
            self._classify_discussion_state_failure(error, execution, job)
        finally:
            if execution.provider_task is not None and not execution.provider_task.done():
                execution.provider_task.cancel()
                await asyncio.gather(execution.provider_task, return_exceptions=True)
            if execution.lease is not None:
                execution.lease.release()

    def _discussion_attempt_callback(self, execution, job):
        def finish_state_attempt(error: BaseException | None = None) -> None:

            if execution.actual_attempts == 0 or execution.attempt_finished:
                return
            outcome = "success" if error is None else classify_pipeline_failure(error)
            raw_status = getattr(error, "status_code", None)
            http_status = raw_status if type(raw_status) is int and 100 <= raw_status <= 599 else None
            error_class = type(error).__name__ if error is not None else None
            if error_class not in {None, "CancelledError", "TimeoutError", "ReadTimeout", "ConnectTimeout",
                    "ConnectError", "HTTPStatusError", "HTTPException", "RuntimeError", "ValueError", "TypeError"}:
                error_class = "provider_error"
            self.pipeline_traces.record_provider_attempt_outcome(str(job["id"]), 1, outcome,
                branch="discussion_state", runtime="direct", http_status=http_status, error_class=error_class,
                monotonic_ns=time.monotonic_ns())
            execution.attempt_finished = True
        return finish_state_attempt

    async def _acquire_discussion_state_lease(self, discussion, execution):
        if self.v2_persistence is None or self.v2_persistence.discussion_request_state(discussion.meeting_id, discussion.metadata) != "valid":
            raise IntelligenceEvidenceSuperseded("discussion state changed before execution")
        discussion.config = llm_service.LlmConfig.from_env()
        if discussion.config is None:
            raise IntelligenceEvidenceSuperseded("discussion state provider was disconnected")
        while execution.lease is None:
            self._sync_realtime_provider_reservations()
            self._sync_deep_provider_reservations()
            if time.time_ns() // 1_000_000 >= discussion.deadline:
                raise IntelligenceDeadlineExceeded("discussion state background budget expired")
            if self.v2_persistence.discussion_request_state(discussion.meeting_id, discussion.metadata) != "valid":
                raise IntelligenceEvidenceSuperseded("discussion state changed while waiting")
            execution.lease = self.provider_lane_registry.try_acquire_discussion_state()
            if execution.lease is None:
                await asyncio.sleep(0.05)

    def _freeze_discussion_state_request(self, discussion, job, execution):
        frozen_ids = {item["segment_id"] for item in discussion.metadata["evidence"]}
        discussion.frozen_segments = [item for item in _v2_complete_transcript(self.v2_persistence, discussion.meeting_id) if item["segment_id"] in frozen_ids]
        discussion.frozen_by_id = {item["segment_id"]: item for item in discussion.frozen_segments}
        if any(binding["segment_id"] not in discussion.frozen_by_id or
               (int(discussion.frozen_by_id[binding["segment_id"]]["revision"]), discussion.frozen_by_id[binding["segment_id"]]["evidence_hash"])
               != (binding["revision"], binding["evidence_hash"]) for binding in discussion.metadata["evidence"]):
            raise IntelligenceEvidenceSuperseded("discussion state changed before packet construction")
        def paragraph(item):
            return {"id": item["segment_id"], "text": str(item.get("normalized_text") or item.get("text") or ""),
                    "revision": int(item.get("revision") or 1),
                    "start_ms": item.get("started_at_ms"), "end_ms": item.get("ended_at_ms")}
        discussion.fresh_segments = [item for item in discussion.frozen_segments if int(item["transcript_seq"]) > int(discussion.metadata.get("semantic_from_seq") or 0)]
        new_paragraphs = [paragraph(item) for item in discussion.fresh_segments[-MAX_NEW_PARAGRAPHS:]]
        new_ids = {item["id"] for item in new_paragraphs}
        prior_paragraphs = [paragraph(item) for item in discussion.frozen_segments if item["segment_id"] not in new_ids]
        context = discussion.metadata["discussion_context"]
        open_items = [{"id": point["id"], "type": point.get("entity_type") or default_kind,
                       "text": point.get("text") or "", "status": point.get("status") or "open"}
                      for field, default_kind in (("constraints", "decision"), ("open_points", "open_question"))
                      for point in context.get(field, []) if isinstance(point, Mapping) and point.get("id")]
        discussion.request = RealtimeIntelligenceRequest.from_payload(meeting_id=discussion.meeting_id, state_revision=int(discussion.metadata["anchor_seq"]),
            trigger_type="discussion_update", work_item_id=job["id"], new_paragraphs=new_paragraphs,
            context_paragraphs=prior_paragraphs[-MAX_CONTEXT_PARAGRAPHS:], retrieval_paragraphs=prior_paragraphs[:-MAX_CONTEXT_PARAGRAPHS],
            rolling_state={"topic": {"title": context.get("current_problem") or ""} if context.get("last_semantic_seq") else None, "discussion": context,
                           "open_items": open_items, "current_answer": None, "version": int(discussion.metadata["anchor_seq"])},
            allow_paragraph_revisions=False)
        execution.paragraph_counts = {"new": len(discussion.request.new_paragraphs), "context": len(discussion.request.context_paragraphs),
                            "retrieval": len(discussion.request.retrieval_paragraphs)}
        self._record_v2_provenance_stage(job, "route_decision", attributes={"route": "direct_semantic"})

    def _discussion_state_instruction(self, messages):
        bounded_messages = [dict(message) for message in messages]
        bounded_messages[0]["content"] = (
            "你是中文讨论工作记忆整理器。本轮只维护本场讨论状态，不生成建议、不做正文校对。"
            "只输出遵守用户包 output_contract 的 JSON，固定字段 paragraph_revisions、topic_update、state_changes、follow_up 全部存在；paragraph_revisions=[]，follow_up=null。"
            "根据冻结原话更新当前方案、约束、未决问题和已回应内容；不能用常识补出项目现状、人物归属、待办或风险。"
            "先沿 state_task.latest_focus_paragraphs 的 id 和 source_group 读取对应组的完整原话，按真实 transcript_seq 判断此刻交流焦点，再用较早原话补齐事实与问答；这些引用不重复正文。"
            "rolling_state.discussion 是上一轮工作记忆，不自动代表现在仍在讨论它。pending_segment_ids 只表示本轮需理解或重新核对，较早原文待复核不表示旧主题仍是当前话题。"
            "最新短答、补充或否定若仍在回应较早问题，要结合前文理解，不能仅因原话短或换了措辞就切题。交流确已转向时，以最新焦点原话命名新题，不从旧 current_problem 的概括重新 add 旧主题；旧事实和问答仍按所属议题维护。"
            "state_task.pending_segment_ids 尚未被理解，包括 new_paragraphs 以及只读 context/retrieval 中标记待理解的较早原文。"
            "首次 topic=null、discussion.inferred=true 的 current_problem 只是宿主临时摘录，不代表方案和问题已被理解，不能据此省略提取。"
            "type=decision 同时承载已知背景事实、候选方案和已采用方案。原话明确提出当前方案但尚未拍板，记录 decision/add 或 update、status=candidate；不能等最终决定才记住方案。"
            "例如原话‘暂定方案A，尚未拍板’，记录候选A。例子不是本场事实，不可照抄例子或证据。"
            "原话明确在本轮选择并采用方案才用 adopted，正式投影可记为已确认决策；暂定、猜测或仅描述已有做法不能当作采用。"
            "已知背景事实、已有做法或既有安排用 confirmed，仅保留工作记忆，不表示本轮作出决策；不能把背景事实改成候选或采用，也不额外推导待办、负责人或期限。"
            "type 只用 decision/action_item/risk/open_question；operation 只用 add/update/resolve，未变更返回空列表。"
            "明确回答问题时以同一 item_id 返回 open_question/resolve，content 写该问题的实际回答；确定的否定答案仍是回答，不代表问题未解决。"
            "问题证据与回答证据必须分开：open_question/add 的 evidence_quote 引用提问；resolve 的 evidence_quote 只引用对应答复的逐字原话，不含问题、问题复述或整段问答，不用问题原话冒充答案。content可简要说明答复含义，不能把补写的解释作为原话引文。"
            "短答‘有/没有/可以/不可以’只有在原话明确对应同一个问题、肯定或否定含义确定时才闭环；不得推导原话没有确认的细节。‘暂未确定/不清楚/可能’以及换题、沉默或含糊应答保留原问题未决，不用resolve或终态status，也不能用含糊回应替换原问题的提问引文。"
            "同段例子‘存在备用方案吗？有。’：同一item_id先add引用‘存在备用方案吗？’，再resolve只引用‘有。’，不能引用‘存在备用方案吗？有。’作为答复。该例子不是本场事实。"
            "每个问答引文必须在各自证据段中唯一定位；短答重复时，可保留原有标点或扩展到实际答复的相邻原话以消除歧义，不能把提问拼进答复。无法唯一定位或多个问题无法确定短答对应哪一个时，保留未决，不猜归属。"
            "即使问题未存入 rolling_state，若同批较早原文提问、随后明确回答，必须先以同一 item_id 返回 open_question/add 引用提问，再返回 open_question/resolve 引用明确答复；不得只有未知ID的resolve。"
            "answered/resolved/closed/done 等终态status也表示闭环，必须满足同一问答证据条件，不能绕过resolve校验。"
            "每段 transcript_seq 是宿主真实转写顺序，start_ms/end_ms 是音频时间；new/context/retrieval仅是用途分组，不代表先后。答复必须晚于提问；同段问答须分别引用可唯一定位、问在前答在后的原话。"
            "相关动作、背景事实或某动作已完成不等于回答具体问题；无法确定明确回答时保留open_question，不闭环、不补猜。"
            "topic_update 在无变化时为null；首次命名或新议题用add，同一议题命名完善用update。切题必须引用新题原话，新状态只维护新议题，旧未解问题留在旧题历史。"
            "切题的同批原话若先明确回答 rolling_state.discussion.open_points 中已有的旧问题，仍须以该旧问题的稳定 item_id 返回 open_question/resolve，content写本轮实际回答并引用本轮逐字原话；宿主将这条回应归入旧题，不复制到新题。"
            "这个跨题例外只适用于输入中已有的旧 open_question；未知ID、其他类型、只说暂停或换题、未明确回答时不能据此关闭旧问题。不要把旧题未解问题再次add到新题，也不要把自己的建议当成用户已回应。"
            "所有正式变化必须引用 new/context/retrieval 的有效 paragraph id及逐字 evidence_quote。status、owner、deadline只有原话确认才可断言；source_track不是说话人。"
            "topic_update和current_attention中的evidence_quote优先从所指同一正式段内连续复制一段原文。不得改写、补字、调标点或把多个段落拼成一段引文；title/summary/content可独立概括，不能充当原文引用。"
        )
        return bounded_messages

    def _discussion_state_prompt_packet(self, bounded_messages, discussion):
        packet = json.loads(bounded_messages[1]["content"])
        packet["retrieval_paragraphs"] = [paragraph.to_prompt_dict() for paragraph in discussion.request.retrieval_paragraphs]
        for group in ("new_paragraphs", "context_paragraphs", "retrieval_paragraphs"):
            for item in packet[group]:
                item["transcript_seq"] = int(discussion.frozen_by_id[item["id"]]["transcript_seq"])
        visible_paragraphs = {item["id"]: (group, item)
                              for group in ("new_paragraphs", "context_paragraphs", "retrieval_paragraphs")
                              for item in packet[group]}
        latest_focus = sorted((item for item in discussion.frozen_segments
                               if str(item.get("normalized_text") or item.get("text") or "").strip()),
                              key=lambda item: int(item["transcript_seq"]))[-2:]
        focus_refs = []
        for source in latest_focus:
            group, item = visible_paragraphs[source["segment_id"]]
            focus_refs.append({**{key: item[key] for key in ("id", "transcript_seq", "revision", "start_ms", "end_ms")},
                               "source_group": group})
        packet["state_task"] = {"scope": "current_meeting_discussion", "semantic_from_seq": int(discussion.metadata.get("semantic_from_seq") or 0),
                                "pending_segment_ids": [item["segment_id"] for item in discussion.fresh_segments],
                                "latest_focus_paragraphs": focus_refs}
        return packet, focus_refs

    def _add_current_discussion_attention(
        self, discussion, focus_refs, packet, STATE_ATTENTION_CONTRACT, CURRENT_ATTENTION_OUTPUT_CONTRACT,
        bounded_messages, parameters,
    ):
        if discussion.requires_attention:
            if [item["id"] for item in focus_refs] != discussion.metadata.get("attention_focus_segment_ids"):
                raise IntelligenceEvidenceSuperseded("discussion attention focus differs from frozen input")
            packet["state_task"]["attention_contract"] = STATE_ATTENTION_CONTRACT
            packet["output_contract"]["current_attention"] = CURRENT_ATTENTION_OUTPUT_CONTRACT
            bounded_messages[0]["content"] += (
                "本轮另外必须输出 current_attention，遵守 output_contract 的专有结构；它不生成建议。"
                "current_focus.observations只选一至两条逐字原话，不新增自由活动标题。"
                "object/setting/purpose未知时填null；确已确认才用引用对象，不能因较早背景猜当前对象、场所、目的或说话者。逐字命中并不证明该背景属于最新动作。"
                "引用对象恰好只有evidence_segment_ids和evidence_quote两键；前者是输入已有段落id数组，后者是该段的原话字符串。不能用summary/text/value代替，也不能加其他键，未知细节仍为null。"
                "relation用same_topic/changed/interlude/uncertain/unknown；插曲或关系不确定不表示旧问题已解决，也不强行新建议题。"
                "contribution_opportunity独立判断此刻有没有尚待回应的判断、取舍、风险或具体澄清需求；status用present/none/uncertain。"
                "只有旧题可分析或假设旧目标仍活跃不足以present。对象或关系不明但原话有明确待决条件仍可present，不把操作指令或短答一律静默。"
                "present时intent用ask_question/compare_options/formulate_response/freeform并引用关键当前需求；none/uncertain时intent=null。"
                "reason是解释，不是已知事实。opportunity_id只继承输入current_attention顶层已有宿主ID或填null，不自造身份、版本、覆盖游标。"
                "四字段即使无变化也输出current_attention；current_problem/topic_update不用于补猜最新场景，旧问答仍保留所属议题。"
            )
        bounded_messages[1]["content"] = json.dumps(packet, ensure_ascii=False)
        if discussion.config.api_style == "responses" and re.fullmatch(r"gpt-6-sol(?:[.-][A-Za-z0-9][A-Za-z0-9.-]*)?", discussion.config.model):
            parameters["reasoning_effort"] = "low"

    async def _complete_discussion_state_request(
        self, messages, discussion, STATE_ATTENTION_CONTRACT, CURRENT_ATTENTION_OUTPUT_CONTRACT, parameters,
        execution, job, transport, finish_state_attempt, split_state_attention_content,
    ):
        bounded_messages = self._discussion_state_instruction(messages)
        packet, focus_refs = self._discussion_state_prompt_packet(bounded_messages, discussion)
        self._add_current_discussion_attention(
            discussion, focus_refs, packet, STATE_ATTENTION_CONTRACT, CURRENT_ATTENTION_OUTPUT_CONTRACT,
            bounded_messages, parameters,
        )
        execution.failure_stage = "provider_call"
        self.pipeline_traces.record_provider_attempt(str(job["id"]), 1, branch="discussion_state",
            runtime="direct", monotonic_ns=time.monotonic_ns())
        execution.actual_attempts += 1
        try:
            transported = await transport.complete(bounded_messages, **parameters)
        except BaseException as error:
            finish_state_attempt(error)
            raise
        finish_state_attempt()
        timing = getattr(transported, "timings", None)
        observe_provider_timing(self.pipeline_traces, trace_id=str(job["id"]), meeting_id=discussion.meeting_id,
            job_id=str(job["id"]), timings={name: getattr(timing, name, None)
                for name in ("started_at", "connected_at", "first_token_at", "completed_at")})
        execution.failure_stage = "provider_result"
        execution.validation_phase = "core_contract"
        if discussion.requires_attention:
            core_content, execution.raw_attention, present = split_state_attention_content(transported.content)
            if present:
                transported = replace(transported, content=core_content)
        return transported

    def _state_only_discussion_provider(
        self, discussion, STATE_ATTENTION_CONTRACT, CURRENT_ATTENTION_OUTPUT_CONTRACT, execution, job,
        transport, finish_state_attempt, split_state_attention_content,
    ):
        class StateOnlyProvider:
            async def complete(_provider, messages, **parameters):

                return await self._complete_discussion_state_request(
                    messages, discussion, STATE_ATTENTION_CONTRACT, CURRENT_ATTENTION_OUTPUT_CONTRACT,
                    parameters, execution, job, transport, finish_state_attempt, split_state_attention_content,
                )
        return StateOnlyProvider

    def _start_discussion_state_request(self, discussion, execution, StateOnlyProvider):
        def before_attempt(attempt):
            if attempt != 1:
                raise RuntimeError("discussion state permits exactly one provider call")
            if self.v2_persistence.discussion_request_state(discussion.meeting_id, discussion.metadata) != "valid":
                raise IntelligenceEvidenceSuperseded("discussion state changed before provider call")
            self._enforce_llm_budget(discussion.meeting_id, purpose="discussion_state", config=discussion.config)
        def record_usage(usage, _attempt):

            execution.observed_usage = usage
            self._record_llm_usage(discussion.meeting_id, purpose="discussion_state", config=discussion.config, usage=usage)
        execution.provider_task = asyncio.create_task(run_realtime_intelligence(request=discussion.request, provider=StateOnlyProvider(),
            before_attempt=before_attempt, on_usage=record_usage, allow_repair=False))

    async def _await_discussion_state_result(self, execution, discussion):
        while not execution.provider_task.done():
            await asyncio.wait({execution.provider_task}, timeout=0.2)
            if execution.provider_task.done():
                break
            if self.provider_lane_registry.has_urgent_work or self.v2_persistence.discussion_request_state(discussion.meeting_id, discussion.metadata) != "valid":
                raise IntelligenceEvidenceSuperseded("discussion state preempted for current work")
            if time.time_ns() // 1_000_000 >= discussion.deadline:
                raise IntelligenceDeadlineExceeded("discussion state provider deadline expired")
        result = execution.provider_task.result()
        return result

    async def _commit_discussion_state_response(self, execution, discussion, parse_current_attention, job, result):
        execution.validation_phase = "current_attention" if discussion.requires_attention else None
        validated_attention = parse_current_attention(execution.raw_attention, request=discussion.request, metadata=discussion.metadata) if discussion.requires_attention else None
        self._record_v2_provenance_stage(job, "response_validation")
        execution.failure_stage = "response_serialization"
        response = result["response"].to_dict()
        response.update(paragraph_revisions=[], follow_up=None, coach_decision=None, coach_intervention=None,
                        input_context=discussion.metadata["input_context"])
        if discussion.requires_attention:
            response["current_attention"] = validated_attention
        execution.failure_stage = "formal_context"
        formal_context = build_llm_first_event_context(request=discussion.request, response=result["response"], job_id=job["id"],
            batch_id=realtime_intelligence_batch_id(discussion.request), provider=llm_service.provider_identifier(discussion.config), model=result.get("model") or discussion.config.model)
        self.app.state.llm_first_event_contexts[job["id"]] = formal_context
        execution.failure_stage = "host_projection"
        applied = await asyncio.to_thread(self.v2_persistence.apply_intelligence_response, meeting_id=discussion.meeting_id, job_id=job["id"],
                                         response=response, now_ms=time.time_ns() // 1_000_000)
        self._record_v2_provenance_stage(job, "persistence_commit", attributes={"state_only": True})
        self._record_v2_provenance_stage(job, "projection_commit", attributes={"state_only": True})
        return response, formal_context, applied

    def _project_discussion_state_result(self, execution, discussion, applied, response, formal_context, result):
        execution.failure_stage = "result_projection"
        current_discussion = self.v2_persistence.get_current_discussion(discussion.meeting_id) or {}
        current_context = current_discussion.get("context") or {}
        state_projection = applied.get("state_projection")
        if state_projection is None and applied.get("idempotent") is True:
            # An older process can have committed before crashing without
            # this audit field. The newly returned model declaration is
            # not evidence of what that old transaction accepted.
            state_projection = {"schema_version": "discussion_state_projection.v1",
                "accepted_operations": [], "accepted_operation_count": 0,
                "rejected_operations": [], "rejected_operation_count": 0,
                "rejections_truncated": False, "legacy_projection_unavailable": True}
        if not isinstance(state_projection, Mapping):
            raise RuntimeError("discussion state projection audit is missing")
        accepted_topic = (applied["accepted_topic_update"] if "accepted_topic_update" in applied
                          else None if state_projection.get("legacy_projection_unavailable") else response.get("topic_update"))
        formal_context["topic_evidence"] = ({"segment_ids": list(accepted_topic.get("evidence_segment_ids") or []),
            "quote": accepted_topic.get("evidence_quote") or ""} if accepted_topic else None)
        return {"schema_version": "v2_discussion_state_job_output.v1", "task_mode": "discussion_state", "applied": applied,
                "discussion_identity": {"topic_id": current_discussion.get("work_item_id"),
                    "analysis_basis_revision": current_context.get("analysis_basis_revision"),
                    "last_semantic_seq": current_context.get("last_semantic_seq")},
                "formal_event_context": formal_context, "provider_attempt_count": result["provider_attempt_count"],
                "repair_attempted": False, "usage": result.get("usage"), "model": result.get("model") or discussion.config.model,
                "transport_mode": result["transport_mode"], "ttft_ms": result["ttft_ms"],
                "state_projection": state_projection,
                "current_attention": applied.get("current_attention"),
                "declared_topic_operation": (response.get("topic_update") or {}).get("operation"),
                "state_interpretation": {"topic_operation": (accepted_topic or {}).get("operation"),
                    "topic_evidence_segment_ids": list((accepted_topic or {}).get("evidence_segment_ids") or []),
                    "state_operations": [{key: change.get(key) for key in ("type", "operation", "item_id", "evidence_segment_ids")}
                                         for change in state_projection["accepted_operations"]]},
                "declared_state_operations": [{key: change.get(key) for key in ("type", "operation", "item_id", "status", "evidence_segment_ids")}
                                              for change in response.get("state_changes") or []]}

    def _classify_discussion_state_failure(self, error, execution, job):
        if isinstance(error, IntelligenceResponseValidationError) and execution.failure_stage == "provider_result":
            self.pipeline_traces.revise_provider_attempt_validation(str(job["id"]), 1, branch="discussion_state",
                runtime="direct", error_class="IntelligenceResponseValidationError")
            self._record_v2_provenance_stage(job, "response_validation", status="failed", reason="response_rejected")
        elif execution.failure_stage == "host_projection":
            self._record_v2_provenance_stage(job, "persistence_commit", status="failed", reason="state_host_projection_failed")
        error.safe_failure_output = state_failure_output(error, failure_stage=execution.failure_stage,
            provider_attempt_count=execution.actual_attempts, usage=execution.observed_usage, paragraph_counts=execution.paragraph_counts,
            validation_phase=execution.validation_phase if execution.failure_stage == "provider_result" else None)
        raise
