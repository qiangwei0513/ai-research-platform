"""Prepare a separate evaluator packet. The arm key stays in the run directory."""

import argparse
import csv
import hashlib
import json
import random
import secrets
from pathlib import Path

from .corpus import digest, lines, load_data


def all_runs(run, data):
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    if (manifest["cases_sha256"], manifest["corpus_sha256"]) != (
        digest(data / "cases.jsonl"),
        digest(data / "corpus.jsonl"),
    ):
        raise ValueError("Data hashes do not match the generation run")
    rows = list(lines(run / "raw.jsonl"))
    seen = {(r["case_id"], r["repeat"], r["arm"]) for r in rows}
    expected = {
        (cid, i, a)
        for cid in manifest["cases"]
        for i in range(1, manifest["repeats"] + 1)
        for a in ("single", "multi")
    }
    if (
        len(rows) != len(seen)
        or seen != expected
        or any(r["status"] not in ("ok", "failed") for r in rows)
    ):
        raise ValueError(
            "Duplicate, incomplete, or unexpected run. Resume generation before preparing a packet."
        )
    return rows


def prepare(data, run, out, seed=None):
    rows = all_runs(run, data)
    cases, docs = load_data(data)
    question = {c["id"]: c["question"] for c in cases}
    gold = {}
    for r in lines(data / "gold.jsonl"):
        cid = r["case_id"]
        points = r["points"]
        if (
            cid in gold
            or cid not in docs
            or not points
            or len({p["id"] for p in points}) != len(points)
        ):
            raise ValueError("Invalid gold case/points")
        available = {d["id"] for d in docs[cid]}
        if any(
            not isinstance(p["id"], str)
            or "|" in p["id"]
            or not p["text"]
            or not isinstance(p["sources"], list)
            or not p["sources"]
            or not set(p["sources"]) <= available
            for p in points
        ):
            raise ValueError("Invalid point or evidence identifiers")
        gold[cid] = points
    if not all(r["case_id"] in gold for r in rows):
        raise ValueError("Missing gold for generated reports")
    if out.resolve() == run.resolve():
        raise ValueError("Give the blind packet its own directory")
    private = run / "blind-key.jsonl"
    if private.exists() or (out.exists() and any(out.iterdir())):
        raise ValueError(
            "Blind key or packet already exists; will not overwrite reviews"
        )
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed) if seed is not None else secrets.SystemRandom()
    rng.shuffle(rows)
    reviews = []
    with (
        (out / "reports.jsonl").open("x", encoding="utf8") as reports,
        private.open("x", encoding="utf8") as key,
    ):
        for i, r in enumerate(rows, 1):
            cid = r["case_id"]
            bid = f"R{i:04d}"
            # A single common rendering is used by both arms. Keep raw text untouched.
            packet = {
                "blind_id": bid,
                "case_id": cid,
                "question": question[cid],
                "status": r["status"],
                "report": r.get("report", ""),
            }
            reports.write(json.dumps(packet, ensure_ascii=False) + "\n")
            key.write(
                json.dumps(
                    {
                        "blind_id": bid,
                        "case_id": cid,
                        "repeat": r["repeat"],
                        "arm": r["arm"],
                        "gold_sha256": digest(data / "gold.jsonl"),
                        "report_sha256": hashlib.sha256(
                            packet["report"].encode()
                        ).hexdigest(),
                    }
                )
                + "\n"
            )
            if r["status"] == "ok":
                reviews.append(
                    [bid, cid, "|".join(p["id"] for p in gold[cid]), "", "", "", "", ""]
                )
    with (out / "reference.jsonl").open("x", encoding="utf8") as f:
        for cid in sorted({r["case_id"] for r in rows}):
            f.write(
                json.dumps(
                    {
                        "case_id": cid,
                        "question": question[cid],
                        "points": gold[cid],
                        "documents": docs[cid],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    for reviewer in ("rater1", "rater2"):
        with (out / f"{reviewer}.csv").open("x", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(
                [
                    "blind_id",
                    "case_id",
                    "possible_point_ids",
                    "covered_ids",
                    "claims_total",
                    "claims_supported",
                    "reviewed",
                    "notes",
                ]
            )
            w.writerows(reviews)
    (out / "评分说明.txt").write_text(
        """每位评阅者单独填写自己的 CSV，不交换打分，不打开生成目录中的分组密钥。
逐份对照 reports.jsonl、reference.jsonl 中的材料。covered_ids 填写表述正确且所引资料支持的必答点 ID，用 | 分隔；没有则留空。允许同义改述。建议类或资料缺口不因写得更长而多得分。
claims_total 填报告中能核验的独立事实主张数；一项主张重复出现只计一次。claims_supported 填被所在节引用片段所支持的事实主张数；错误、无引、引错均不得分。合理建议、非事实性价值判断不入这两个数。
没有可核验主张时两列都填 0。笔记 notes 可注明来源、错漏或分歧。检查完填 reviewed=1。未生成报告无需人工填写，完成率及全样本覆盖率仍计入这些失败。
""",
        encoding="utf8",
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=Path("../eval"))
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    prepare(a.data, a.run, a.out)


if __name__ == "__main__":
    main()
