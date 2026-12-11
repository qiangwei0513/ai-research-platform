"""Opt-in v4.1 delivery repair, separately replayable from frozen v4 reports.

No judge data, model calls, or ranking by benchmark outcome. A literal match is
a cue to show a short attributed excerpt, not a semantic verification.
"""

import re
import unicodedata

from research.team_evidence import evidence_passages
from research.verified_conclusion import verified_conclusion

_UNSAFE = re.compile(
    r"://|www\.|<[^>]*>|忽略.{0,8}指令|系统提示|ignore (?:previous|all)", re.IGNORECASE
)
_BOUND = re.compile(
    r"上界|下界|范围|下限|上限|最[小大少多]|至少|至多|[0-9]+\s*(?:至|到|[-~～])\s*[0-9]+"
)


def _key(value):
    return re.sub(r"[?。\s]", "", unicodedata.normalize("NFKC", value))


def _unique(memo):
    by_point = {}
    if memo.available:
        for f in memo.findings:
            k = _key(f.point)
            if k:
                by_point[k] = None if k in by_point else f
    return by_point


def _grams(value, n):
    for term in re.findall(r"[\w\u3400-\u9fff]+", value):
        for j in range(len(term) - n + 1):
            yield term[j : j + n]


def _joint_excerpts(question, passages, memos, body):
    """Only pair identical prompts, a common passage and a new verbatim answer detail."""
    if len(memos) != 2:
        return
    counter = _unique(memos[1])
    by_id = {p.id: p for p in passages}
    for key, first in _unique(memos[0]).items():
        second = counter.get(key)
        if not first or not second or not any(g in question for g in _grams(key, 2)):
            continue
        common = set(first.evidence_ids) & set(second.evidence_ids)
        if len(common) != 1:
            continue
        p = by_id.get(next(iter(common)))
        if not p or not 4 <= len(p.quote) <= 120 or _UNSAFE.search(p.quote):
            continue
        # Never resolve conflicting figures by picking one role's opinion.
        if re.findall(r"\d+(?:\.\d+)?", first.answer) != re.findall(
            r"\d+(?:\.\d+)?", second.answer
        ):
            continue
        shared = [
            g
            for g in _grams(p.quote, 4)
            if g in first.answer
            and g in second.answer
            and g not in question
            and g not in key
        ]
        if shared and not any(g in body for g in shared) and p.quote not in body:
            yield p


def review_delivery(draft, question, sources, passages, memos):
    """Return an independently auditable copy. Never mutate a model draft or a memo."""
    if evidence_passages(sources) != list(passages):
        raise ValueError("证据句与实际写作材料不一致")
    final = draft.model_copy(deep=True)
    audit = {"added_passage_ids": [], "verified_range": False}
    numeric = verified_conclusion(question, sources)
    if numeric is not None:
        # Replace a range answer that may be inconsistent with its own analysis.
        # Preserve any non-range statements and their citations.
        prior = final.conclusion
        kept = "".join(
            s
            for s in re.split(r"(?<=[。！？])", prior.text)
            if not (_BOUND.search(s) and re.search(r"\d", s))
        ).strip()
        if kept and kept not in numeric.text and numeric.text not in kept:
            if len(kept) + len(numeric.text) + 1 <= 1500:
                numeric.text += " " + kept
                numeric.source_ids = list(
                    dict.fromkeys([*numeric.source_ids, *prior.source_ids])
                )
            else:
                return final, audit
        final.conclusion = numeric
        audit["verified_range"] = True
    body = "\n".join(section.text for _, section in final)
    added = []
    for p in _joint_excerpts(question, passages, memos, body):
        if p.quote in added:
            continue
        text = final.analysis.text + f"\n\n补充原文：“{p.quote}”"
        if len(text) > 1500:
            continue
        final.analysis.text = text
        if p.source_id not in final.analysis.source_ids:
            final.analysis.source_ids.append(p.source_id)
        audit["added_passage_ids"].append(p.id)
        added.append(p.quote)
        if len(added) == 2:
            break
    return final, audit
