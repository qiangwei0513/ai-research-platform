"""Compute paired, case-level comparisons and blind-review summaries."""

import argparse
import csv
import hashlib
import json
import statistics
from collections import defaultdict
from pathlib import Path

from .blind import all_runs
from .corpus import digest, lines


def mean(xs):
    vals = [v for v in xs if v is not None]
    return round(statistics.mean(vals), 6) if vals else None


def evaluate(data, run, raters=()):
    rows = all_runs(run, data)
    metrics = {}
    for r in rows:
        k = (r["case_id"], r["repeat"], r["arm"])
        u = r["usage"]
        metrics[k] = {
            "completion": int(r["status"] == "ok"),
            "seconds": r["duration_s"],
            "searches": r["search_queries"],
            "model_calls": r["model_calls"],
            "tokens": u["input_tokens"] + u["output_tokens"]
            if u.get("usage_complete")
            else None,
        }
    if raters:
        if len({Path(p).resolve() for p in raters}) != len(raters):
            raise ValueError("Duplicate ratings file")
        key_list = list(lines(run / "blind-key.jsonl"))
        key = {k["blind_id"]: (k["case_id"], k["repeat"], k["arm"]) for k in key_list}
        rowmap = {(r["case_id"], r["repeat"], r["arm"]): r for r in rows}
        gold_hash = digest(data / "gold.jsonl")
        if (
            len(key) != len(rows)
            or set(key.values()) != set(metrics)
            or any(
                k["gold_sha256"] != gold_hash
                or k["report_sha256"]
                != hashlib.sha256(
                    rowmap[key[k["blind_id"]]].get("report", "").encode()
                ).hexdigest()
                for k in key_list
            )
        ):
            raise ValueError("Blind key, reports or gold changed")
        success = {bid for bid, k in key.items() if metrics[k]["completion"]}
        gold = {
            r["case_id"]: {p["id"] for p in r["points"]}
            for r in lines(data / "gold.jsonl")
        }
        grades = defaultdict(list)
        for rater in raters:
            seen = set()
            with Path(rater).open(encoding="utf-8-sig", newline="") as handle:
                for r in csv.DictReader(handle):
                    bid = r["blind_id"]
                    if (
                        bid not in success
                        or bid in seen
                        or r["reviewed"].strip() != "1"
                    ):
                        raise ValueError(
                            f"Incomplete, duplicate or unexpected review: {bid}"
                        )
                    cid = key[bid][0]
                    stated = (
                        r["covered_ids"].strip().split("|")
                        if r["covered_ids"].strip()
                        else []
                    )
                    if (
                        r["case_id"] != cid
                        or len(set(stated)) != len(stated)
                        or not set(stated) <= gold[cid]
                    ):
                        raise ValueError(f"Invalid point IDs for {bid}")
                    n, m = int(r["claims_total"]), int(r["claims_supported"])
                    if not 0 <= m <= n:
                        raise ValueError(f"Invalid claim counts for {bid}")
                    grades[key[bid]].append(
                        (len(stated) / len(gold[cid]), m / n if n else None)
                    )
                    seen.add(bid)
            if seen != success:
                raise ValueError("Missing ratings for successful reports")
        for k, s in metrics.items():
            grades_k = grades[k]
            s["coverage_all"] = mean(g[0] for g in grades_k) if s["completion"] else 0.0
            s["support_completed"] = mean(g[1] for g in grades_k)

    def summary(group):
        return {name: mean(r[name] for r in group) for name in group[0]}

    case_ids = sorted({k[0] for k in metrics})
    cases = []
    for c in case_ids:
        condition = {}
        for arm in ("single", "multi"):
            condition[arm] = summary(
                [v for k, v in metrics.items() if k[0] == c and k[2] == arm]
            )
        cases.append({"case_id": c, **condition})
    result = {
        "rater_count": len(raters),
        "attempts": len(rows),
        "case_count": len(case_ids),
        "complete_token_attempts": sum(
            v["tokens"] is not None for v in metrics.values()
        ),
        "arms": {arm: summary([c[arm] for c in cases]) for arm in ("single", "multi")},
        "per_case": cases,
    }
    result["denominators"] = {}
    for arm in ("single", "multi"):
        group = {k: v for k, v in metrics.items() if k[2] == arm}
        den = {
            "attempts": len(group),
            "completed": sum(v["completion"] for v in group.values()),
            "attempts_with_complete_tokens": sum(
                v["tokens"] is not None for v in group.values()
            ),
            "cases_with_complete_tokens": len(
                {k[0] for k, v in group.items() if v["tokens"] is not None}
            ),
        }
        if raters:
            den["cases_for_coverage"] = len(case_ids)
            den["reports_with_scorable_claims"] = sum(
                v["support_completed"] is not None for v in group.values()
            )
            den["cases_with_scorable_claims"] = len(
                {k[0] for k, v in group.items() if v["support_completed"] is not None}
            )
        result["denominators"][arm] = den
    if raters:
        diffs = [
            c["multi"]["coverage_all"] - c["single"]["coverage_all"] for c in cases
        ]
        result["paired_case_coverage"] = {
            "mean_delta_multi_minus_single": mean(diffs),
            "multi_wins": sum(d > 1.0e-6 for d in diffs),
            "ties": sum(abs(d) <= 1.0e-6 for d in diffs),
            "single_wins": sum(d < -1.0e-6 for d in diffs),
        }
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=Path("../eval"))
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--rater",
        type=Path,
        action="append",
        default=[],
        help="Repeat for each independently completed CSV",
    )
    a = p.parse_args()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    output = evaluate(a.data, a.run, a.rater)
    a.out.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps(output["arms"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
