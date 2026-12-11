"""Bounded pre-publication checks; a valid citation or an omitted source is not a semantic verdict."""

import re
from decimal import Decimal, DecimalException

from research.factual_editor import arithmetic

# Only explicit decimal arithmetic with an equals sign (never evaluate arbitrary code).
_EQ = re.compile(
    r"(?<![\d.])((?:\d+(?:\.\d+)?\s*[-+*/×÷−]\s*)+\d+(?:\.\d+)?)\s*[=＝]\s*(\d+(?:\.\d+)?)(?![.\d])"
)
_COMPARE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(分钟|小时|元|人|件|张|个|本|次|种)[，,\s]*(不超过|未超过|未超|小于|少于|超过|大于|多于|不低于|不少于)\s*(\d+(?:\.\d+)?)\s*\2"
)


def math_errors(text):
    errors = []
    for m in _EQ.finditer(text):
        try:
            value = arithmetic(m[1], m[1])
            expected = Decimal(m[2])
            if value is not None and abs(value - expected) > Decimal("0.00001"):
                errors.append(f"重算 {m[0]}，左边的值为 {value:g}。舍入请明确说明。")
        except DecimalException:
            continue
    for m in _COMPARE.finditer(text):
        a, b = Decimal(m[1]), Decimal(m[4])
        op = m[3]
        good = (
            a <= b
            if op in {"不超过", "未超过", "未超"}
            else a >= b
            if op in {"不低于", "不少于"}
            else a < b
            if op in {"小于", "少于"}
            else a > b
        )
        if not good:
            errors.append(f"数值关系 {m[0]} 不成立，请核对条件。")
    return errors


def check_answer(answer, passages, memos, receipts=()):
    if answer is None:
        return [("format", "初稿未产生可验证的四节结构。")]
    keys = {p.id for p in passages}
    used = set()
    issues = []
    for k, sec in answer:
        refs = set(sec.evidence_ids)
        used.update(refs & keys)
        if (
            not sec.text.strip()
            or len(sec.text) > 1500
            or re.search(r"://|www\.", sec.text, re.IGNORECASE)
            or not refs
            or not refs <= keys
        ):
            issues.append(
                ("format", f"{k} 正文或证据句编号有误，须给出实际支持本节的有效编号。")
            )
        issues.extend(("math", f"{k}：{s}") for s in math_errors(sec.text))
    # Only explicitly requested, source-verified set intervals. Numbers in a
    # calculation or citations alone do not demonstrate that the report states a range.
    for receipt in receipts:
        if receipt.get("op") not in {"union_bounds", "intersection_bounds"}:
            continue
        lo, hi, unit = (re.escape(str(receipt[k])) for k in ("lower", "upper", "unit"))

        def number(value):
            return rf"(?<![0-9.]){value}(?![0-9.])"

        body = answer.conclusion.text + "。" + answer.analysis.text
        paired = re.search(
            number(lo)
            + rf"\s*(?:{unit})?\s*(?:至|到|和|与|[-–—~～，,])\s*"
            + number(hi),
            body,
        )
        labelled = re.search(
            r"(?:至少|最少|最低|下[界限])[^。；]{0,8}" + number(lo), body
        ) and re.search(r"(?:至多|最多|最高|上[界限])[^。；]{0,8}" + number(hi), body)
        if not paired and not labelled:
            issues.append(
                (
                    "math",
                    f"请逐项对照计算凭据，把所问集合的上下限和条件写清。{receipt['formula']}。{receipt['boundary']}",
                )
            )
    if memos:
        for f in memos[0].findings:
            if not set(f.evidence_ids) & used:
                issues.append(
                    (
                        "coverage",
                        f"复核是否漏答「{f.point}」，涉及证据句 {f.evidence_ids}；原文无关时可不用。",
                    )
                )
    return issues


def severity(issues):
    return tuple(
        sum(k == key for k, _ in issues) for key in ("format", "math", "coverage")
    )
