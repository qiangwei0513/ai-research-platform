"""Optional v4.1 rendering of an independently reproducible two-set interval."""

import re
from decimal import Decimal

from research.grounded_calculator import Operand, calculate_grounded, verified_hints
from research.schemas import ReportSection


def _asks_for_range(question: str) -> bool:
    # "多少" alone can ask for a point estimate. In particular, "适用范围"
    # asks where a rule applies, not for a numerical interval.
    return bool(
        re.search(
            r"上下[界限]|取值范围|数值范围|数量范围|可能范围|可取范围|"
            r"(?:交集|并集|去重后|重合|人数|总数|个数|[总净]量)(?:的)?(?:可能的?)?(?:范围|区间)|"
            r"(?:给出|求出|确定|推算|计算)(?:其|一个|合理的?|可能的?)?(?:范围|区间)",
            question,
        )
        or (
            re.search(r"最[小少低]|下[界限]|至少", question)
            and re.search(r"最[大多高]|上[界限]|至多", question)
        )
    )


def verified_conclusion(question: str, sources: list[dict]) -> ReportSection | None:
    """Return a sourced conclusion only for one requested, three-operand interval.

    The three operands are the two internally distinct counts and a verified
    minimum overlap. Source IDs identify documents, so several operands can
    legitimately have the same ID. Neither source order nor titles imply a role.
    """
    if not isinstance(question, str) or not _asks_for_range(question):
        return None
    if not isinstance(sources, list):
        return None
    docs = {}
    for row in sources:
        if not isinstance(row, dict):
            return None
        sid, snippets = row.get("id"), row.get("snippets")
        if (
            type(sid) is not int
            or sid < 1
            or str(sid) in docs
            or not isinstance(snippets, list)
            or not all(isinstance(s, str) for s in snippets)
        ):
            return None
        docs[str(sid)] = snippets
    hints = verified_hints(question, docs)
    if len(hints) != 1 or not isinstance(hints[0], dict):
        return None
    receipt = hints[0]
    op, proofs = receipt.get("op"), receipt.get("sources")
    if (
        receipt.get("ok") is not True
        or op not in ("union_bounds", "intersection_bounds")
        or not isinstance(proofs, list)
        or len(proofs) != 3
        or not all(isinstance(p, dict) for p in proofs)
    ):
        return None
    # Rebind all three quotes to the original snippets, recheck units and
    # quantities, and refuse inconsistent provenance or stale bounds.
    operands = [{k: p.get(k) for k in Operand.model_fields} for p in proofs]
    replay = calculate_grounded({"op": op, "operands": operands}, docs)
    if not replay.get("ok") or replay != receipt:
        return None

    a, b, confirmed = (int(Decimal(p["value"].replace(",", ""))) for p in proofs)
    smaller = min(a, b)
    low, high, unit = receipt["lower"], receipt["upper"], receipt["unit"]
    union = op == "union_bounds"
    name = "合并总数" if union else "交集"
    premise = "按同一口径分别去重后，"
    if low == high:
        text = (
            f"{premise}{name}的上下限均为{low}{unit}。"
            f"两组分别有{a}{unit}和{b}{unit}，已确认的交集下限为{confirmed}{unit}，"
            f"恰好达到较小组的全部数量，"
        )
        text += (
            f"因此合并总数为{a}+{b}−{confirmed}={low}{unit}。"
            if union
            else f"因此交集可确定为{low}{unit}。"
        )
    else:
        text = f"{premise}{name}最少{low}{unit}、最多{high}{unit}。"
        if union:
            text += (
                f"已确认重合{confirmed}{unit}，这只是交集下限，重合数不超过较小组的{smaller}{unit}。"
                f"合并下限为{a}+{b}−{smaller}={low}{unit}，上限为{a}+{b}−{confirmed}={high}{unit}。"
            )
        else:
            text += (
                f"下限取已确认的重合数{confirmed}{unit}，"
                f"上限取两组计数{a}{unit}和{b}{unit}中的较小值。"
            )
        text += "仅凭这些数量无法确定唯一值，还需核实完整的重合数。"
    return ReportSection(
        text=text, source_ids=[int(sid) for sid in receipt["source_ids"]]
    )
