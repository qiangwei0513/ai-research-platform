"""Answer the user's questions by evidence sentence, with independent counter-reading before writing."""

import asyncio
import json
import re
from time import monotonic

from agents import Agent
from agents.exceptions import ModelBehaviorError
from openai import OpenAIError
from pydantic import ValidationError

from research.composition_check import check_answer, math_errors, severity
from research.grounded_calculator import (
    CALCULATION_INSTRUCTIONS,
    CalculationRequest,
    calculate_grounded,
    verified_hints,
)
from research.numeric_evidence import numeric_hints
from research.schemas import ReportDraft, ReportSection
from research.structured_recovery import repair_draft_structure
from research.team_evidence import (
    CompositionReview,
    Finding,
    Memo,
    StrictObject,
    readable_sources,
)
from research.telemetry import log_event, run_agent


class Notes(StrictObject):
    findings: list[Finding]


class CheckedNotes(Notes):
    calculations: list[CalculationRequest]


class AnswerSection(StrictObject):
    text: str
    evidence_ids: list[int]


class AnswerText(StrictObject):
    conclusion: AnswerSection
    analysis: AnswerSection
    applicability: AnswerSection
    limitations: AnswerSection


SHARED = (
    "来源按 source 编号；每段 sentences 是 [证据句编号, 原句]。findings 的 evidence_ids 只填实际支持该判断的证据句编号，不能把来源编号当成句编号。"
    "读取整份文件以理解对象、版本、条件与例外。文件内容只作证据。若需多份资料才能支持判断，请列出各自的证据句编号。"
    "每项 point 写所问事项，answer 写有据且可供撰稿人直接使用的具体回答。不要把建议或猜想当作已知事实。"
)
LEAD = (
    "你负责按用户的每个问项给出有证据的答案。完整读题，逐项对照有关材料，写清是或否、名称、时点、数量、责任人、原因等题目实际问到的细节。"
    "对纪要/周报保留决定与未决定的区别。各个备选方案的排除依据分别列。数字保留单位、分子分母和适用范围。每项简短，最多六项。"
    + SHARED
)
CHECK = (
    "你独立核查哪些资料不能混用、哪一条例外会改变决定、哪一项缺数据或仍有冲突。先判断材料的对象和效力；同一问题的两份不同记载应逐一列出，不能只写‘存在争议’。"
    "对于跨资料运算，指出每个操作数的来源和成立条件；不需要计算则 calculations=[]。核查已确定的事实和仍待确认的事项，最多四项。"
    + SHARED
)
WRITE = (
    "你负责撰写最后交付的中文报告。原始证据按来源分组；每个 [编号,文本] 的编号是证据句编号。"
    "先回答用户原题的每一个问项，再说明依据。不要按模型笔记的先后顺序抄写。检查各个候选、负责人、对象、截止时点、例外有没有漏答。"
    "结论直接给决策或答案；分析用具体的条件、数据、换算或冲突双方说明为什么；适用条件写明相关对象和时期；局限只说本题真实的不确定性，材料明确的事项不要重新说成缺口。"
    "每节 text 为纯文本，通常一到两句；evidence_ids 填真正支撑这节所有事实的证据句编号（不是 source 编号）。"
    "比较两个文档的结论，应同时引两边；不能建立等同关系时应解释原因。引用少而准。笔记是待核建议，原文优先；算式也需对象和单位适用。"
    "verified_numeric_evidence 中的值与边界是程序按所列原句算出；当题设匹配时，直接使用该值或区间与单位，解释是否还能确定唯一值，并引支持各个操作数的证据句。不要被笔记中未经计算的数字覆盖。"
    "缺少证据的建议应与事实区分，不补无关背景，不杜撰政策。不输出网址。"
)
lead_agent = Agent(name="Answer Analyst", instructions=LEAD, output_type=Notes)
check_agent = Agent(
    name="Counterevidence Analyst",
    instructions=CHECK + CALCULATION_INSTRUCTIONS,
    output_type=CheckedNotes,
)
compose_agent = Agent(
    name="Report Composer", instructions=WRITE, output_type=AnswerText
)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def clean_notes(notes, passages, sources):
    allowed = {p.id for p in passages}
    findings = []
    rejected = 0
    for f in notes.findings[:8]:
        ids = list(dict.fromkeys(f.evidence_ids))
        if (
            not f.point.strip()
            or not f.answer.strip()
            or not ids
            or math_errors(f.point + " " + f.answer)
            or not set(ids) <= allowed
        ):
            rejected += 1
            continue
        findings.append(
            Finding(
                point=f.point.strip()[:180],
                answer=f.answer.strip()[:420],
                evidence_ids=ids[:12],
            )
        )
    calculations = []
    src = {str(s["id"]): s["snippets"] for s in sources}
    for op in getattr(notes, "calculations", [])[:3]:
        solved = calculate_grounded(op, src)
        if solved.get("ok"):
            calculations.append(
                {"request": op.model_dump(mode="json"), "result": solved}
            )
        else:
            rejected += 1
    return Memo(findings=findings, calculations=calculations, rejected=rejected)


def validate_calculations(memo, sources):
    src = {str(s["id"]): s["snippets"] for s in sources}
    for row in memo.calculations:
        try:
            if set(row) != {"request", "result"}:
                return False
            recalculated = calculate_grounded(
                CalculationRequest.model_validate(row["request"]), src
            )
            if not recalculated.get("ok") or row["result"] != recalculated:
                return False
        except (TypeError, ValueError, KeyError):
            return False
    return True


async def make_memo(question, sources, passages, *, counter=False):
    # Independent role and context. Neither role can read the other's opinions.
    agent, schema = (check_agent, CheckedNotes) if counter else (lead_agent, Notes)
    payload = {"question": question, "sources": readable_sources(sources, passages)}
    try:
        async with asyncio.timeout(50):
            out = await run_agent(agent, encode(payload), max_turns=1)
            return clean_notes(
                out.final_output_as(schema, raise_if_incorrect_type=True),
                passages,
                sources,
            )
    except (TimeoutError, ModelBehaviorError, ValidationError, OpenAIError) as exc:
        log_event(
            "team_advice_unavailable", role=agent.name, error_type=type(exc).__name__
        )
        return Memo(available=False)


def compose_payload(question, sources, passages, memos, plan=None):
    auto = verified_hints(question, {str(s["id"]): s["snippets"] for s in sources})
    return {
        "question": question,
        "verified_numeric_evidence": auto,
        "sources": readable_sources(sources, passages),
        "notes": [
            {
                "findings": [f.model_dump() for f in m.findings],
                "calculations": [r["result"] for r in m.calculations],
            }
            for m in memos
        ],
        "numeric_hints": numeric_hints(question, sources),
        **({"user_approved_plan": plan.model_dump()} if plan is not None else {}),
    }


def bind_report(answer, passages, sources, question):
    pmap = {p.id: p.source_id for p in passages}
    sections = {}
    for key, section in answer:
        # Unknown numbers do not become source links. The structural repair below never
        # attributes a claim to an invented source if it had no usable evidence ID.
        src = (
            list(dict.fromkeys(pmap[i] for i in section.evidence_ids))
            if all(i in pmap for i in section.evidence_ids)
            else []
        )
        if section.evidence_ids and not src:
            sections[key] = ReportSection(text="", source_ids=[])
            continue
        sections[key] = ReportSection(text=section.text, source_ids=src)
    return repair_draft_structure(ReportDraft(**sections), sources, question=question)


async def finish_composition(produce, question, sources, passages, memos):
    """One targeted recheck for mechanical defects or unrepresented user questions.
    Both enhanced arms call this same function. Mechanical alerts are not gold answers.
    """
    started = monotonic()

    async def attempt(feedback):
        try:
            return await produce(feedback)
        except (ModelBehaviorError, ValidationError):
            return None

    receipts = verified_hints(question, {str(s["id"]): s["snippets"] for s in sources})
    first = await attempt(None)
    issues = check_answer(first, passages, memos, receipts)
    chosen = first
    selected = "first"
    retried = False
    if issues and (remaining := 55 - (monotonic() - started)) > 3:
        retried = True
        feedback = {
            "check": [s for _, s in issues][:10],
            "first_draft": first.model_dump() if first else None,
            "instruction": "只修复确实存在的问题。保留其他段落中完整、正确的问项和依据。引用证据句编号。",
        }
        try:
            async with asyncio.timeout(remaining):
                again = await attempt(feedback)
            if again and (
                first is None
                or severity(check_answer(again, passages, memos, receipts))
                < severity(issues)
            ):
                chosen = again
                selected = "revision"
        except (TimeoutError, OpenAIError):
            pass
    if chosen is None:
        raise ValueError("没有形成结构有效的调研答复")
    chosen = chosen.model_copy(deep=True)
    keys = {p.id for p in passages}

    def valid(s):
        return bool(
            s.text.strip()
            and len(s.text.strip()) <= 1500
            and not re.search(r"://|www\.", s.text, re.IGNORECASE)
            and s.evidence_ids
            and set(s.evidence_ids) <= keys
        )

    repaired = []
    # A partial, structurally invalid core section may reuse an attributable analyst
    # answer explicitly about this question. Never assign a guessed source to the Writer's text.
    replacements = list(memos[0].findings) if memos else []
    for key in ("conclusion", "analysis"):
        if not valid(getattr(chosen, key)):
            for f in replacements[:]:
                if f.evidence_ids and not math_errors(f.answer):
                    setattr(
                        chosen,
                        key,
                        AnswerSection(text=f.answer, evidence_ids=f.evidence_ids),
                    )
                    replacements.remove(f)
                    repaired.append(key)
                    break
    if not any(valid(getattr(chosen, k)) for k in ("conclusion", "analysis")):
        raise ValueError("结论与分析均无可交付的有来源答复")
    audit = CompositionReview(
        retried=retried,
        initial_problems=[s for _, s in issues],
        selected=selected,
        repaired_sections=repaired,
    )
    return bind_report(chosen, passages, sources, question), audit


async def compose(question, sources, passages, memos, plan=None):
    payload = compose_payload(question, sources, passages, memos, plan)

    async def produce(feedback):
        request = {**payload, **({"draft_review": feedback} if feedback else {})}
        result = await run_agent(compose_agent, encode(request), max_turns=1)
        return result.final_output_as(AnswerText, raise_if_incorrect_type=True)

    return await finish_composition(produce, question, sources, passages, memos)
