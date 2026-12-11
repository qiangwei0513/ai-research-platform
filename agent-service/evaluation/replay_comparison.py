"""Verify the three archived report sets and score their new, matched blind reviews.

This secondary analysis replays a delivery change on seen cases. No model calls,
new generation timings or independent test-set claims are made here.
"""

import json
from hashlib import sha256
from pathlib import Path

from .corpus import digest, lines
from .version_comparison import average, read_ratings

ROOT = Path(__file__).resolve().parents[2] / "eval"
ARMS = ("single", "strong_single", "multi_41")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def indexed(path, field, arm=None):
    result = {}
    for row in lines(path):
        if arm and row["arm"] != arm:
            continue
        key = row[field]
        require(key not in result, f"Duplicate key {key} in {path.name}")
        result[key] = row
    return result


def content_hash(value):
    return sha256(value.encode("utf8")).hexdigest()


def verify(root):
    previous = root / "results-v4"
    replay = root / "development-v41"
    packet = replay / "comparison"
    original = previous / "pack"
    metadata = json.loads((original / "private/manifest.json").read_text())
    for name, batch in (("legacy", "legacy"), ("new", "team")):
        require(
            digest(previous / batch / "raw.jsonl")
            == metadata["runs"][name]["raw_sha256"],
            f"{batch} trial archive changed",
        )
    refs = original / "public/reference.jsonl"
    require(
        digest(refs) == metadata["artifacts"]["public/reference.jsonl"],
        "Reference changed",
    )
    ref = indexed(refs, "case_id")
    source = {
        "single": indexed(previous / "legacy/raw.jsonl", "case_id", "single"),
        "strong_single": indexed(previous / "team/raw.jsonl", "case_id", "single"),
        "multi_41": indexed(replay / "replay-l.jsonl", "case_id"),
    }
    before = indexed(previous / "team/raw.jsonl", "case_id", "multi")
    require(
        len(ref) == 18
        and all(set(rows) == set(ref) for rows in [before, *source.values()]),
        "The complete L suite is required",
    )
    keys = indexed(packet / "blind-key.jsonl", "blind_id")
    reports = indexed(packet / "reports.jsonl", "blind_id")
    expected = {(c, arm) for c in ref for arm in ARMS}
    require(
        keys.keys() == reports.keys()
        and len(keys) == len(expected)
        and {(k["case_id"], k["arm"]) for k in keys.values()} == expected,
        "Incomplete or duplicate pairs",
    )
    for bid, key in keys.items():
        cid, arm = key["case_id"], key["arm"]
        row, blind = source[arm][cid], reports[bid]
        require(
            blind["status"] == key["status"] == row["status"] == "ok"
            and blind["case_id"] == cid
            and blind["question"] == ref[cid]["question"]
            and blind["report"] == row["report"]
            and content_hash(row["report"]) == key["report_sha256"],
            f"Report mismatch {bid}",
        )
        if arm == "multi_41":
            raw = before[cid]["report"]
            require(
                row["original_sha256"] == content_hash(raw)
                and row["changed"] == (raw != row["report"]),
                f"Replay origin mismatch {cid}",
            )
    changed = sorted(c for c, r in source["multi_41"].items() if r["changed"])
    return keys, {c: v["points"] for c, v in ref.items()}, changed


def score(root=ROOT):
    keys, gold, changed = verify(root)
    folder = root / "development-v41/comparison/ratings"
    grades = read_ratings([folder / "a.csv", folder / "b.csv"], keys, gold)
    per_case = {c: {} for c in sorted(gold)}
    for bid, v in keys.items():
        per_case[v["case_id"]][v["arm"]] = {
            "coverage": average([g[0] for g in grades[bid]]),
            "support": average([g[1] for g in grades[bid]]),
        }
    overall = {}
    for arm in ARMS:
        rows = [r[arm] for r in per_case.values()]
        overall[arm] = {
            k: average([row[k] for row in rows]) for k in ("coverage", "support")
        }
        overall[arm]["support_denominator"] = sum(
            row["support"] is not None for row in rows
        )
    comparisons = {}
    for arm in ARMS[:2]:
        delta = [
            r["multi_41"]["coverage"] - r[arm]["coverage"] for r in per_case.values()
        ]
        comparisons[arm] = {
            "delta_pp": 100 * average(delta),
            "wins": sum(d > 1e-9 for d in delta),
            "ties": sum(abs(d) <= 1e-9 for d in delta),
            "losses": sum(d < -1e-9 for d in delta),
        }
    return {
        "scope": "seen_cases_delivery_replay",
        "cases": len(gold),
        "reports": len(keys),
        "raters": 2,
        "changed_vs_v4": changed,
        "arms": overall,
        "multi_41_vs": comparisons,
        "per_case": per_case,
    }


if __name__ == "__main__":
    print(json.dumps(score(), ensure_ascii=False, indent=2))
