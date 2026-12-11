"""Opt-in v4 recovery for invalid structured outputs. No model or search retries."""

import re

from agents.exceptions import ModelBehaviorError
from pydantic import ValidationError

from research import planner_agent, writer_agent
from research.schemas import (
    ReportDraft,
    ReportSection,
    SearchBundle,
    SearchItem,
    SearchPlan,
    validate_search_plan,
)
from research.telemetry import log_event

# These are the business errors raised by validate_search_plan in all profiles.
# Other ValueErrors can come from the SDK, client configuration or budget hooks.
_PLAN_ERRORS = {
    "研究目标必须为 1～2000 字符",
    "搜索计划必须包含 2～3 个任务",
    "搜索词必须为 1～500 字符，搜索理由必须为 1～1000 字符",
    "搜索计划包含重复的搜索词",
}
_BODY_URL = re.compile(r"://|www\.", re.IGNORECASE)
_FORMAT_LINE = re.compile(
    r"^\s*(?:(?:报告|回答|输出|写作|排版)(?:写作|格式)?(?:要求|格式)|"
    r"(?:output|response|formatting)\s+(?:format|requirements|instructions))\s*[:：]",
    re.IGNORECASE,
)


def _known_output_error(exc, expected):
    """Recognize output validation only. Never record exception text or model data."""
    if isinstance(exc, ValidationError):
        return exc.title == expected.__name__
    if isinstance(exc, ModelBehaviorError):
        return str(exc).startswith("Invalid JSON when parsing ")
    if type(exc) is TypeError:
        return str(exc) == f"Final output is not of type {expected.__name__}"
    return (
        expected is SearchPlan and type(exc) is ValueError and str(exc) in _PLAN_ERRORS
    )


def _checked_question(question):
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 5000:
        raise ValueError("研究问题长度必须在 1～5000 字符之间")
    return question.strip()


def _subject(question):
    lines = [line for line in question.splitlines() if not _FORMAT_LINE.match(line)]
    return " ".join(" ".join(lines).split()) or question


def _short(text, limit):
    # Keep qualifiers on both ends when a very long question has no clause boundaries.
    if len(text) <= limit:
        return text
    head = (limit - 1) // 2
    return text[:head] + " " + text[-(limit - 1 - head) :]


def _fallback_plan(question):
    subject = _subject(question)
    clauses = [
        s.strip()
        for s in re.split(
            r"[，,；;。！？!?\n]+|[.]\s+(?=[A-Z])|以及|\band\s+also\b", subject
        )
        if s.strip()
    ]
    # Keep distinct focuses; include the final subquestion when the user asks many.
    clauses = list(dict.fromkeys(clauses)) or [subject]
    first = clauses[0]
    if len(clauses) > 3:
        clauses = [first, clauses[1], clauses[-1]]
    chinese = bool(re.search(r"[\u3400-\u9fff]", subject))
    primary, scope = (
        ("原始记录", "适用范围 限制条件")
        if chinese
        else ("primary records", "scope and limitations")
    )
    quoted = re.search(r"[《“「]([^》”」]{1,55})[》”」]", first)
    anchor = quoted[1] if quoted else first[:24].strip()
    if not chinese and not quoted:
        anchor = " ".join(first.split()[:5])
    tasks = []
    seen = set()

    def add(query, reason):
        query = " ".join(query.split())
        if query.casefold() not in seen:
            seen.add(query.casefold())
            tasks.append(SearchItem(query=query, reason=reason))

    add(
        f"{_short(first, 120)} {primary}",
        f"查找与“{_short(first, 80)}”直接相关的原始记录。",
    )
    for clause in clauses[1:]:
        query = _short(clause, 120)
        if anchor and anchor.casefold() not in query.casefold():
            query = f"{anchor} {query}"
        add(query, f"在同一研究对象下核对“{_short(clause, 80)}”。")
    if len(tasks) == 1:
        add(
            f"{_short(first, 120)} {scope}",
            f"核对有关“{_short(first, 80)}”的资料覆盖哪些对象，以及结论的适用条件。",
        )
    return validate_search_plan(SearchPlan(goal=_short(subject, 2000), searches=tasks))


async def create_robust_plan(question: str) -> SearchPlan:
    """Return the proposal that should be displayed, approved and executed verbatim."""
    question = _checked_question(question)
    try:
        plan = await planner_agent.create_plan(question)
        return validate_search_plan(plan)
    except (ValueError, TypeError, ModelBehaviorError) as exc:
        if not _known_output_error(exc, SearchPlan):
            raise
        log_event(
            "structured_output_recovery", stage="planner", error_type=type(exc).__name__
        )
    return _fallback_plan(question)


def _terms(text):
    # Overlap only selects which attributed excerpt to show. It never certifies a claim.
    text = text.casefold()
    terms = set(re.findall(r"[a-z0-9]+", text))
    for part in re.findall(r"[\u3400-\u9fff]+", text):
        terms.update(part[i : i + 2] for i in range(len(part) - 1))
    return terms


def _excerpts(sources):
    for source in sources:
        for snippet in source["snippets"]:
            if not _BODY_URL.search(snippet):
                yield source["id"], snippet
                continue
            # Avoid rendering a URL in the body or chopping a sentence mid-qualifier.
            for sentence in re.split(r"(?<=[。！？])|\n+|(?<=[.!?])\s+", snippet):
                sentence = sentence.strip()
                if sentence and not _BODY_URL.search(sentence):
                    yield source["id"], sentence


def repair_draft_structure(
    draft: ReportDraft | None, sources: list[dict], *, question: str = ""
) -> ReportDraft:
    """Keep well-formed sections. Replace invalid sections with labeled, sourced material.

    sources must be the ordered output of prepare_sources. No unknown citation is
    remapped to a real one. Uncited scope/limitation notes are permitted by the
    shared report schema. This check makes no claim about factual entailment.
    """
    if not sources:
        raise ValueError("没有获得可用的搜索片段，无法恢复报告")
    known = {s["id"] for s in sources}
    remaining = list(dict.fromkeys(_excerpts(sources)))
    focus = _terms(_subject(question))
    result = {}
    changed = []
    # If all sections lack citations, replace the conclusion with attributable material.
    has_citation = draft is not None and any(
        s.source_ids
        and set(s.source_ids) <= known
        and 0 < len(s.text.strip()) <= 1500
        and not _BODY_URL.search(s.text)
        for _, s in draft
    )
    for name in ReportDraft.model_fields:
        section = getattr(draft, name, None)
        if (
            section is not None
            and 0 < len(section.text.strip()) <= 1500
            and not _BODY_URL.search(section.text)
            and set(section.source_ids) <= known
            and (
                section.source_ids
                or (has_citation and name in {"applicability", "limitations"})
            )
        ):
            result[name] = section
            continue
        changed.append(name)
        if name in {"conclusion", "analysis"}:
            valid = set(section.source_ids) & known if section else set()
            ranked = sorted(
                remaining,
                key=lambda entry: (
                    entry[0] in valid,
                    len(focus & _terms(entry[1])),
                ),
                reverse=True,
            )
            if ranked:
                number, quote = ranked[0]
                remaining.remove((number, quote))
                result[name] = ReportSection(
                    text=f"本节原稿未通过结构校验。可核对的检索原文为“{quote}”。",
                    source_ids=[number],
                )
            else:
                result[name] = ReportSection(
                    text="本节原稿未通过结构校验。已检索到所列来源，此处未形成独立判断。",
                    source_ids=[sources[0]["id"]],
                )
        else:
            text = (
                "已展示的材料仅限检索所得片段。原稿未提供可保留的适用范围说明。"
                if name == "applicability"
                else "原稿未提供可保留的局限说明，具体资料缺口仍待核对。"
            )
            result[name] = ReportSection(text=text, source_ids=[])
    if changed:
        log_event("draft_structure_recovered", sections=changed)
    return ReportDraft(**result)


async def create_robust_draft(
    question: str, plan: SearchPlan, bundle: SearchBundle, *, reviewed: bool = False
) -> ReportDraft:
    """One Writer call. A malformed output may be replaced before independent review."""
    question = _checked_question(question)
    sources = writer_agent.prepare_sources(bundle)
    try:
        draft = await writer_agent.draft_report(
            question, plan, bundle, reviewed=reviewed, independent_review=True
        )
    except (ValueError, TypeError, ModelBehaviorError) as exc:
        if not _known_output_error(exc, ReportDraft):
            raise
        log_event(
            "structured_output_recovery", stage="writer", error_type=type(exc).__name__
        )
        draft = None
    return repair_draft_structure(draft, sources, question=question)
