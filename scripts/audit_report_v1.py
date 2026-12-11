"""Reconstruct the v1 evidence audit from the archived run. No network or writes."""

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "eval"
RUN = DATA / "results" / "qwen3-4b"


def jsonl(path):
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def digest(content):
    return hashlib.sha256(content).hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def audit():
    manifest = json.loads((RUN / "manifest.json").read_text(encoding="utf-8"))
    for name in ("cases", "corpus"):
        require(
            digest((DATA / f"{name}.jsonl").read_bytes()) == manifest[f"{name}_sha256"],
            f"{name} does not match v1 run manifest",
        )
    corpus = {d["url"]: d for d in jsonl(DATA / "corpus.jsonl")}
    gold = {row["case_id"]: row["points"] for row in jsonl(DATA / "gold.jsonl")}
    gold_digest = digest((DATA / "gold.jsonl").read_bytes())
    keys = {
        (r["case_id"], r["repeat"], r["arm"]): r for r in jsonl(RUN / "blind-key.jsonl")
    }
    ratings = []
    for reviewer in ("a", "b"):
        with (DATA / "results" / "model-ratings" / f"rater-{reviewer}.csv").open(
            newline="", encoding="utf-8-sig"
        ) as handle:
            data = list(csv.DictReader(handle))
        by_id = {r["blind_id"]: r for r in data}
        require(len(by_id) == len(data), "Duplicate blind rating")
        ratings.append(by_id)

    totals = Counter()
    examples = {}
    trials = [row for row in jsonl(RUN / "raw.jsonl") if row["arm"] == "multi"]
    expected = {
        (cid, rep)
        for cid in manifest["cases"]
        for rep in range(1, manifest["repeats"] + 1)
    }
    require(
        len(trials) == len(expected)
        and {(r["case_id"], r["repeat"]) for r in trials} == expected,
        "Missing or repeated archived multi-Agent trial",
    )
    for r in trials:
        cid, rep = r["case_id"], r["repeat"]
        require(
            r["status"] == "ok",
            "This audit requires complete v1 report and search material",
        )
        key = keys[cid, rep, "multi"]
        require(
            key["report_sha256"] == digest(r["report"].encode("utf-8"))
            and key["gold_sha256"] == gold_digest,
            "Report or gold hash mismatch",
        )
        point_ids = {p["id"] for p in gold[cid]}
        scores = [grade[key["blind_id"]] for grade in ratings]
        covered = [set(filter(None, s["covered_ids"].split("|"))) for s in scores]
        for score, ids in zip(scores, covered, strict=True):
            require(
                score["reviewed"] == "1"
                and score["case_id"] == cid
                and ids <= point_ids
                and set(score["possible_point_ids"].split("|")) == point_ids,
                "Invalid rating",
            )

        # Check the actual source snippets in the writer's bundle, not URLs alone.
        bundle = r["details"]["search"]
        present = set()
        evidence = {}
        for source in bundle["sources"]:
            doc = corpus[source["url"]]
            require(
                doc["case_id"] == cid and doc["text"] in source["snippets"],
                "Unmatched source text",
            )
            present.add(doc["id"])
            evidence[doc["id"]] = doc["text"]
            totals["source_snippet_chars"] += sum(map(len, source["snippets"]))

        seen = set()
        for i, search in enumerate(r["search_history"]):
            hits = set(search["hits"])
            require(
                len(hits) == len(search["hits"]),
                "Unexpected duplicate in one result set",
            )
            totals["search_calls"] += 1
            totals["document_hits"] += len(hits)
            totals["repeat_document_hits"] += len(hits & seen)
            if i:
                totals["later_queries"] += 1
                totals["later_queries_without_new_documents"] += not (hits - seen)
            seen.update(hits)
        require(
            seen == present, "Writer source bundle differs from successful search hits"
        )
        totals["trials"] += 1
        totals["trials_all_gold_sources_present"] += all(
            set(p["sources"]) <= present for p in gold[cid]
        )
        for point in gold[cid]:
            all_present = set(point["sources"]) <= present
            missed_by_both = all(point["id"] not in ids for ids in covered)
            totals["point_trials"] += 1
            totals["point_trials_all_gold_sources_present"] += all_present
            totals["point_trials_missed_by_both"] += missed_by_both
            totals["missed_by_both_all_gold_sources_present"] += (
                missed_by_both and all_present
            )
        totals["branch_summary_chars"] += sum(
            len(task["summary"] or "") for task in bundle["tasks"]
        )
        examples[cid, rep] = {
            "case_id": cid,
            "repeat": rep,
            "blind_id": key["blind_id"],
            "plan": r["details"]["plan"],
            "search_history": r["search_history"],
            "source_texts": evidence,
            "branch_summaries": [task["summary"] for task in bundle["tasks"]],
            "final_report": r["report"],
            "gold_points": gold[cid],
            "ratings": [
                {"covered": sorted(ids), "notes": s["notes"]}
                for s, ids in zip(scores, covered, strict=True)
            ],
        }
    summary = dict(sorted(totals.items()))
    summary["summary_to_source_char_ratio"] = round(
        totals["branch_summary_chars"] / totals["source_snippet_chars"], 4
    )
    return summary, examples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case",
        help="Also show one trial's plan, sources, branch summaries, report and blind ratings",
    )
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    summary, examples = audit()
    result = {"multi_v1": summary}
    if args.case:
        if (args.case, args.repeat) not in examples:
            parser.error("Unknown archived case or repeat")
        result["trial"] = examples[args.case, args.repeat]
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
