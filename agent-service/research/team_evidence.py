"""Stable evidence sentence IDs and validated handoffs used by v4 and its single-role control."""

import re

from pydantic import BaseModel, ConfigDict, Field


class StrictObject(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Passage(StrictObject):
    id: int
    source_id: int
    quote: str


class Finding(StrictObject):
    point: str
    answer: str
    evidence_ids: list[int]


class Memo(StrictObject):
    findings: list[Finding] = Field(default_factory=list, max_length=8)
    calculations: list[dict] = Field(default_factory=list, max_length=3)
    rejected: int = Field(default=0, ge=0)
    available: bool = True


class CompositionReview(StrictObject):
    retried: bool
    initial_problems: list[str]
    selected: str
    repaired_sections: list[str]


class DeliveryReview(StrictObject):
    added_passage_ids: list[int] = Field(max_length=2)
    verified_range: bool


class TeamEvidence(StrictObject):
    passages: list[Passage]
    answers: Memo
    checks: Memo
    composition: CompositionReview
    delivery: DeliveryReview | None = None


def evidence_passages(sources):
    """Round-robin per-document sentences, keeping context within the 900-char source window."""
    buckets = []
    for s in sources:
        sentences = []
        for snippet in s["snippets"]:
            for match in re.finditer(
                r"[^。！？；;\n]+(?:[。！？；;]+|$)|[^。！？；;\n]+", snippet
            ):
                part = match.group().strip()
                for offset in range(0, len(part), 320):
                    span = part[offset : offset + 320]
                    if span and span not in sentences:
                        sentences.append(span)
        buckets.append((s["id"], sentences))
    out = []
    total = 0
    for i in range(max((len(v) for _, v in buckets), default=0)):
        for sid, items in buckets:
            if i >= len(items):
                continue
            quote = items[i]
            if len(out) >= 64 or total + len(quote) > 11000:
                return out
            out.append(Passage(id=len(out) + 1, source_id=sid, quote=quote))
            total += len(quote)
    return out


def readable_sources(sources, passages):
    return [
        {
            "source": s["id"],
            "title": s["title"],
            "sentences": [[p.id, p.quote] for p in passages if p.source_id == s["id"]],
        }
        for s in sources
    ]


def valid_memo(memo, passages):
    ids = {p.id for p in passages}
    return not (not memo.available and (memo.findings or memo.calculations)) and all(
        f.point.strip()
        and f.answer.strip()
        and f.evidence_ids
        and len(f.evidence_ids) == len(set(f.evidence_ids))
        and set(f.evidence_ids) <= ids
        for f in memo.findings
    )
