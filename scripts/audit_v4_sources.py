"""After blind grading, distinguish missing retrieval evidence from unused evidence."""

import argparse
import csv
import json
from pathlib import Path


def rows(path):
    return [json.loads(v) for v in path.read_text(encoding="utf8").splitlines() if v]


def audit(data, run, raters):
    points = {
        v["case_id"]: {p["id"]: set(p["sources"]) for p in v["points"]}
        for v in rows(data / "gold.jsonl")
    }
    keys = {
        (v["case_id"], v["arm"]): v for v in rows(run / "pack/private/blind-key.jsonl")
    }
    if len(keys) != 4 * len(points):
        raise ValueError("requires all four systems, one trial per case")
    marks = []
    for path in raters:
        with path.open(encoding="utf-8-sig", newline="") as f:
            marks.append(
                {
                    v["blind_id"]: set(filter(None, v["covered_ids"].split("|")))
                    for v in csv.DictReader(f)
                    if v["reviewed"] == "1"
                }
            )
    summaries = {}
    for batch, arms in [
        ("legacy", {"single": "single", "multi": "legacy_multi"}),
        ("team", {"single": "strong_single", "multi": "new_multi"}),
    ]:
        for trial in rows(run / batch / "raw.jsonl"):
            cid, arm = trial["case_id"], arms[trial["arm"]]
            row = keys[cid, arm]
            if row["status"] != trial["status"]:
                raise ValueError("trial status mismatch")
            s = summaries.setdefault(
                arm,
                {
                    "attempts": 0,
                    "eligible_points": 0,
                    "all_required_documents_retrieved": 0,
                    "missed_by_both_with_all_documents": 0,
                    "missed_by_both_without_all_documents": 0,
                    "disputed_after_delivery": 0,
                    "lost_to_failed_trials": 0,
                },
            )
            s["attempts"] += 1
            hit = set().union(*(set(q["hits"]) for q in trial["search_history"]))
            for pid, needed in points[cid].items():
                s["eligible_points"] += 1
                found = needed <= hit
                s["all_required_documents_retrieved"] += int(found)
                if trial["status"] != "ok":
                    s["lost_to_failed_trials"] += 1
                    continue
                result = [pid in m[row["blind_id"]] for m in marks]
                if not any(result):
                    kind = "with" if found else "without"
                    s[f"missed_by_both_{kind}_all_documents"] += 1
                elif not all(result):
                    s["disputed_after_delivery"] += 1
    return summaries


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=root / "eval/holdout-v4")
    ap.add_argument("--run", type=Path, default=root / "eval/results-v4")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    raters = [args.run / "ratings" / p for p in ("a.csv", "b.csv")]
    summary = audit(args.data, args.run, raters)
    rendered = (
        json.dumps(
            {
                "unit": "gold point within case, unweighted diagnostic; missing required sources measured over actual search hits",
                "arms": summary,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    if args.out:
        with args.out.open("x") as f:
            f.write(rendered)
    else:
        print(rendered, end="")
