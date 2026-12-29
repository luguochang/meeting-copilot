from __future__ import annotations

import re

from .rules import (
    _COACH_ASSERTED_ITEM_QUANTITY_RE,
    _COACH_CHINESE_NUMBER_RE,
    _COACH_CONTEXTUAL_CHINESE_NUMBER_RE,
    _COACH_NEGATIVE_STATE_RE,
    _COACH_NUMBER_RE,
    _COACH_OWNER_ASSIGNMENT_RES,
    _COACH_POSITIVE_STATE_RE,
    _COACH_QUANTITY_REFERENCE_RE,
    _PROPOSAL_NEGATIVE_STATE_RE,
    _PROPOSAL_POSITIVE_STATE_RE,
)


def _normalize_claim_token(value: str) -> str:
    return "".join(str(value or "").casefold().split()).replace("％", "%")


def _claim_tokens(pattern: re.Pattern[str], value: str) -> set[str]:
    return {
        normalized
        for match in pattern.finditer(str(value or ""))
        if (normalized := _normalize_claim_token(match.group(0)))
    }


def _number_claim_tokens(value: str) -> set[str]:
    tokens = _claim_tokens(_COACH_NUMBER_RE, value) | _claim_tokens(
        _COACH_CHINESE_NUMBER_RE,
        value,
    )
    tokens.update(
        normalized
        for match in _COACH_CONTEXTUAL_CHINESE_NUMBER_RE.finditer(str(value or ""))
        if (normalized := _normalize_claim_token(match.group("value")))
    )
    tokens.update(
        _normalize_claim_token(match.group("value"))
        for match in _COACH_QUANTITY_REFERENCE_RE.finditer(str(value or ""))
    )
    tokens.update(
        _normalize_claim_token(match.group("value"))
        for match in _COACH_ASSERTED_ITEM_QUANTITY_RE.finditer(str(value or ""))
    )
    return tokens


def _professional_proposal_number_tokens(value: str) -> set[str]:
    """Treat a proposed single-effect invariant as qualitative idempotence.

    Only the recommendation can use this rule, within the same explicit
    proposal clause and same operation. Retry limits, rates, business quotas,
    factual claims and every other quantity retain the ordinary checks.
    """
    clauses = re.split(r"[，,。；;！？!?\n]+", str(value or ""))
    normalized = []
    for clause in clauses:
        if re.search(r"建议|可以|考虑|是否|能否", clause):
            clause = re.sub(
                r"((?:建议|可以|考虑|是否|能否)[^，,。；;！？!?\n]{0,30}"
                r"(?:同一|相同)(?:个|笔)?[^，,。；;！？!?\n]{0,10}"
                r"(?:请求|事件|回调|订单|操作|业务)[^，,。；;！？!?\n]{0,10}"
                r"(?:只|仅|至多|最多)(?:能|允许|应|会)?"
                r"(?:生效|发放|扣款|记账|写入|退款|触发))(?:一|1)次",
                r"\1",
                clause,
            )
        normalized.append(clause)
    return _number_claim_tokens("，".join(normalized))


def _owner_assignment_values(value: str) -> set[str]:
    owners: set[str] = set()
    for pattern in _COACH_OWNER_ASSIGNMENT_RES:
        for match in pattern.finditer(str(value or "")):
            owner = _normalize_claim_token(match.group(1))
            if owner and owner not in {"谁", "哪位", "哪个人", "何人"}:
                owners.add(owner)
    return owners


def _state_polarities(value: str) -> set[str]:
    polarities: set[str] = set()
    if _COACH_NEGATIVE_STATE_RE.search(str(value or "")):
        polarities.add("negative")
    if _COACH_POSITIVE_STATE_RE.search(str(value or "")):
        polarities.add("positive")
    return polarities


def _proposal_qualifiers(prefix, continuation, match, suffix, polarity, terminator, allow_future_target):
    has_prior_predicate = bool(_state_polarities(prefix))
    conditional = bool(re.fullmatch(
        r"(?:(?:建议|可以|考虑|是否可以|能否)\s*)?(?:若|如果|假如|假设|一旦).{0,30}",
        prefix,
    )) and not has_prior_predicate and not re.search(continuation, prefix)
    temporal_condition = bool(re.fullmatch(
        r"(?:建议|可以|考虑|是否可以|能否)(?:仅在|只在|在|等|待).{0,24}", prefix,
    )) and not has_prior_predicate and bool(re.match(
        r"(?:之后|以后|后|时)(?:再|才|可以|就|则|把|将)", suffix,
    ))
    pending_cue = re.search(
        r"(?:是否|能否|需(?:要)?(?:核对|确认|核实|验证)|待(?:确认|核实|验证)|先(?:确认|核实)|请(?:确认|核实)).{0,24}$",
        prefix,
    )
    pending_check = bool(pending_cue) and not has_prior_predicate and not re.search(
        continuation, prefix[pending_cue.start():] if pending_cue else "",
    )
    # Chinese yes/no forms can overlap the state predicate:
    # 有没有完成 -> prefix ends 有, match starts 没有完成.
    # Only exempt the immediately adjacent interrogative. A
    # question in a different clause must not hide an assertion.
    adjacent_question = (
        (polarity == "negative" and prefix.endswith("有")
         and not prefix.endswith(("拥有", "持有", "所有", "占有", "保有"))
         and match.group().startswith("没有"))
        or (polarity == "negative" and prefix.endswith("是")
            and match.group().startswith("不是"))
        or (polarity == "positive" and prefix.endswith("是不是"))
    )
    # Retain the terminator, and require the question particle to
    # end this predicate's short object, not a later assertion.
    postfix_question = bool(re.fullmatch(r".{0,12}?(?:了吗|了么|吗|么)", suffix)) and not (
        _state_polarities(suffix) or re.search(continuation, suffix)
    ) and (not terminator or terminator[0] in "?？。；;,，")
    future_target = allow_future_target and bool(re.fullmatch(
        r"(?:建议|可以|考虑|是否可以|能否)(?:在|等|待).{1,24}"
        r"(?:完成|通过|校验|验收)(?:之后|以后|后)"
        r"(?:把|将).{1,16}(?:切换为|转换为|显示为|标记为|设为)", prefix,
    )) and bool(re.fullmatch(r"(?:了)?", suffix))
    if allow_future_target and not future_target:
        display_target = re.fullmatch(
            r"(?:建议|可以|考虑|是否可以|能否)(?:在|等|待).{1,24}"
            r"(?:停止|完成|通过|校验|验收)(?:之后|以后|后)(?:再|才)?(?:把|将)"
            r"(?:页面(?:状态|文案|提示)?|状态|文案|提示)"
            r"(?:切换为|转换为|显示为|标记为|设为)(?P<quote>[“‘「『\"']?)", prefix,
        )
        if display_target and not has_prior_predicate:
            closing_quote = {"": "", "“": "”", "‘": "’", "「": "」", "『": "』",
                             '"': '"', "'": "'"}[display_target.group("quote")]
            # Only this complete target is proposed; a following
            # assertion or mismatched quote remains source-bound.
            future_target = suffix in {closing_quote, "了" + closing_quote}
    return conditional, temporal_condition, pending_check, adjacent_question, postfix_question, future_target

def _proposal_state_assertions(value: str, *, allow_future_target: bool = False) -> tuple[tuple[str, str], ...]:
    """Locate asserted subject/state spans, keeping local checks out of facts.

    No output is rewritten. Unknown grammar remains an assertion and must bind
    to a source. A cue in a different clause or before another predicate does
    not license this one; quantities, dates and owners are checked separately.
    """
    assertions: list[tuple[str, str]] = []
    continuation = r"(?:并且|而且|但是|然后|同时|另外|此外|所以|因此|因而|从而|且|则|就)"
    for part in re.finditer(r"([^，,。；;！？!?\n]+)([，,。；;！？!?\n]*)", str(value or "")):
        clause, terminator = part.group(1), part.group(2)
        negative_matches = tuple(_PROPOSAL_NEGATIVE_STATE_RE.finditer(clause))
        for polarity, pattern in (("negative", _PROPOSAL_NEGATIVE_STATE_RE),
                                  ("positive", _PROPOSAL_POSITIVE_STATE_RE)):
            for match in pattern.finditer(clause):
                # A positive word inside a negated predicate is not a second
                # completed fact (e.g. "并非已经完成").
                if polarity == "positive" and any(
                    negative.start() <= match.start() < negative.end() for negative in negative_matches
                ):
                    continue
                prefix = clause[:match.start()].strip()
                suffix = clause[match.end():].strip()
                conditional, temporal_condition, pending_check, adjacent_question, postfix_question, future_target = _proposal_qualifiers(
                    prefix, continuation, match, suffix, polarity, terminator, allow_future_target,
                )
                if conditional or temporal_condition or pending_check or adjacent_question or postfix_question or future_target:
                    continue
                # Keep the subject and object, but do not demand that a
                # separately marked professional inference is verbatim too.
                # A connective-looking character may belong to a noun (e.g.
                # "就绪检查"). Keep the full subject instead of guessing where
                # a second assertion or a proposed subject begins.
                subject = prefix
                tail = re.split(r"(?:所以|因此|因而|从而)(?=可以|建议|考虑|需要核对|需要确认|请确认|请核实)", suffix, maxsplit=1)[0]
                assertion = subject + match.group() + tail
                # A bare polarity cannot establish which entity completed it.
                assertions.append((polarity, assertion if subject else ""))
    return tuple(assertions)


def _asserted_proposal_state_polarities(value: str) -> set[str]:
    return {polarity for polarity, _ in _proposal_state_assertions(value)}
