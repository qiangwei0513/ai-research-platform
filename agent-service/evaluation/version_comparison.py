"""Blind matched experiments and score all systems together, including failed attempts."""

import argparse
import csv
import json
import math
import secrets
import statistics
from collections import defaultdict
from itertools import combinations
from pathlib import Path

from .corpus import digest, lines, load_data

ARMS = ("single", "legacy_multi", "new_multi")
FOUR_ARMS = ("single", "legacy_multi", "intermediate_multi", "new_multi")
TEAM_ARMS = ("single", "legacy_multi", "strong_single", "new_multi")


def packet_arms(meta):
    """Schema 1 is the original three-arm archive; schema 2 adds an intermediate run."""
    if meta["schema_version"] == 1 and set(meta["runs"]) == {"legacy", "new"}:
        return ARMS
    if meta["schema_version"] == 2 and set(meta["runs"]) == {
        "legacy",
        "intermediate",
        "new",
    }:
        return FOUR_ARMS
    if (
        meta["schema_version"] == 3
        and set(meta["runs"]) == {"legacy", "new"}
        and meta["runs"]["new"].get("team_pair") is True
    ):
        return TEAM_ARMS
    raise ValueError("Unexpected packet version or set of runs")


MATCH = (
    "schema_version",
    "report_instruction",
    "sdk",
    "model",
    "api",
    "provider_host",
    "cases_sha256",
    "corpus_sha256",
    "cases",
    "repeats",
    "model_call_cap",
    "output_tokens_per_call_cap",
    "wall_clock_cap_s",
    "query_cap",
    "hits_per_query",
    "hitl",
)
CSV_FIELDS = (
    "blind_id",
    "case_id",
    "possible_point_ids",
    "covered_ids",
    "claims_total",
    "claims_supported",
    "reviewed",
    "notes",
)
SEALED = ("public/reports.jsonl", "public/reference.jsonl", "private/blind-key.jsonl")
REVIEW = """只向评阅者分发 public 目录；请各自独立完成一份评分表。
逐份核对 reports.jsonl 与 reference.jsonl。covered_ids 填写报告正确回答且得到所在节引文支持的必答点，用 | 分隔；无则留空。同义表述可得分；多篇材料共同支撑的结论须核对必要前提。
claims_total 填可核验且不重复的独立事实主张数；claims_supported 填其中获所在节所引材料支持的主张数。错误、无引或引错不计为有支持。建议、非事实性价值判断不入这两栏。没有可核验主张时两栏都填 0。评分后填 reviewed=1。
失败试次不填写，覆盖率和完成率的分母包含失败。不要改动 blind_id、case_id 或 possible_point_ids。不按篇幅长短加减分。
"""


def write_json(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def write_rows(path, rows):
    with path.open("x", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def data_hashes(data):
    return {f: digest(data / f) for f in ("cases.jsonl", "corpus.jsonl", "gold.jsonl")}


def read_gold(data, docs):
    gold = {}
    for r in lines(data / "gold.jsonl"):
        c, points = r["case_id"], r["points"]
        if c in gold or c not in docs or not isinstance(points, list) or not points:
            raise ValueError("Invalid gold case or missing points")
        ids = [p["id"] for p in points]
        valid = {d["id"] for d in docs[c]}
        if (
            len(ids) != len(set(ids))
            or any(not isinstance(k, str) or not k.strip() or "|" in k for k in ids)
            or any(
                not isinstance(p["text"], str)
                or not p["text"].strip()
                or not isinstance(p["sources"], list)
                or not p["sources"]
                or not set(p["sources"]) <= valid
                for p in points
            )
        ):
            raise ValueError(f"Invalid point or source in {c}")
        gold[c] = points
    return gold


def check_manifests(old, new, hashes, available, *, team_pair=False):
    if old.get("team_pair", False) is not False or old.get("only_arm") is not None:
        raise ValueError("Expected a paired legacy run")
    if team_pair:
        if new.get("team_pair") is not True or new.get("only_arm") is not None:
            raise ValueError("Need a paired --team-pair run with both arms")
        for field in ("parallel", "order_seed"):
            if old.get(field) != new.get(field):
                raise ValueError(f"Run manifests differ: {field}")
    elif new.get("team_pair", False) is not False or new.get("only_arm") != "multi":
        raise ValueError("Need a paired legacy run and a new --only-arm multi run")
    for k in (*MATCH, "code_sha256", "parallel", "order_seed"):
        if k not in old or k not in new:
            raise ValueError(f"Missing manifest field: {k}")
        if k in MATCH and old[k] != new[k]:
            raise ValueError(f"Run manifests differ: {k}")
    if (old["cases_sha256"], old["corpus_sha256"]) != (
        hashes["cases.jsonl"],
        hashes["corpus.jsonl"],
    ):
        raise ValueError("Question or document hashes differ from run")
    if (
        any(
            not isinstance(old[k], str) or not old[k].strip()
            for k in ("report_instruction", "sdk", "model", "api", "provider_host")
        )
        or old["schema_version"] != 1
        or type(old["hitl"]) is not bool
        or any(
            type(old[k]) is not int or old[k] < 1
            for k in (
                "repeats",
                "model_call_cap",
                "output_tokens_per_call_cap",
                "wall_clock_cap_s",
                "query_cap",
                "hits_per_query",
            )
        )
    ):
        raise ValueError("Invalid experiment settings")
    cs = old["cases"]
    if (
        not isinstance(cs, list)
        or not cs
        or len(set(cs)) != len(cs)
        or not set(cs) <= available
    ):
        raise ValueError("Invalid or duplicate selected cases")


def checked_cost(row):
    u = row["usage"]
    if type(u.get("usage_complete")) is not bool:
        raise ValueError("Missing complete-token indicator")
    cost = {
        "seconds": row["duration_s"],
        "model_calls": row["model_calls"],
        "searches": row["search_queries"],
    }
    if (
        type(cost["seconds"]) not in (int, float)
        or not math.isfinite(cost["seconds"])
        or cost["seconds"] < 0
        or any(
            type(cost[k]) is not int or cost[k] < 0 for k in ("searches", "model_calls")
        )
    ):
        raise ValueError("Invalid cost record")
    cost["tokens"] = None
    if u["usage_complete"]:
        pair = (u["input_tokens"], u["output_tokens"])
        if any(type(v) is not int or v < 0 for v in pair):
            raise ValueError("Invalid complete token count")
        cost["tokens"] = sum(pair)
    return cost


def read_trials(run, manifest, multi_label, *, team_pair=False):
    arms = (
        ["single", "multi"] if multi_label == "legacy_multi" or team_pair else ["multi"]
    )
    single_label = "strong_single" if team_pair else "single"
    remaining = {
        (c, i, a)
        for c in manifest["cases"]
        for i in range(1, manifest["repeats"] + 1)
        for a in arms
    }
    result = []
    for r in lines(run / "raw.jsonl"):
        cid, i, arm = r["case_id"], r["repeat"], r["arm"]
        if type(i) is not int or (cid, i, arm) not in remaining:
            raise ValueError("Duplicate or unexpected trial")
        remaining.remove((cid, i, arm))
        s, report = r["status"], r.get("report", "")
        if (
            s not in ("ok", "failed")
            or not isinstance(report, str)
            or ((s == "ok") != bool(report.strip()))
        ):
            raise ValueError("Invalid report or trial status")
        label = multi_label if arm == "multi" else single_label
        result.append((cid, i, label, s, report, checked_cost(r)))
    if remaining:
        raise ValueError("Incomplete trials; finish the generation run before packing")
    return result


def pack(data, legacy, new, out, intermediate=None, *, team_pair=False):
    if team_pair and intermediate is not None:
        raise ValueError("--team-pair and --intermediate cannot be combined")
    cases, docs = load_data(data)
    gold = read_gold(data, docs)
    qmap = {c["id"]: c["question"] for c in cases}
    hashes = data_hashes(data)
    folders = [("legacy", legacy)]
    if intermediate is not None:
        folders.append(("intermediate", intermediate))
    folders.append(("new", new))
    if len({run.resolve() for _, run in folders}) != len(folders):
        raise ValueError("Each version must come from a distinct run")
    runs = [(name, read_json(run / "manifest.json"), run) for name, run in folders]
    old = runs[0][1]
    for _, m, _ in runs[1:]:
        check_manifests(old, m, hashes, set(qmap), team_pair=team_pair)
    selected = old["cases"]
    if not set(selected) <= set(gold):
        raise ValueError("Missing gold for selected cases")
    provenance = {
        name: {
            "code_sha256": m["code_sha256"],
            "parallel": m["parallel"],
            "order_seed": m["order_seed"],
            "manifest_sha256": digest(run / "manifest.json"),
            "raw_sha256": digest(run / "raw.jsonl"),
        }
        for name, m, run in runs
    }
    if len(
        {(v["manifest_sha256"], v["raw_sha256"]) for v in provenance.values()}
    ) != len(runs):
        raise ValueError("Each version must come from a distinct run, not a copy")
    if team_pair:
        provenance["new"]["team_pair"] = True
    rows = [
        r
        for name, m, run in runs
        for r in read_trials(
            run, m, name + "_multi", team_pair=team_pair and name == "new"
        )
    ]
    secrets.SystemRandom().shuffle(rows)
    refs = [
        {"case_id": c, "question": qmap[c], "points": gold[c], "documents": docs[c]}
        for c in selected
    ]
    public, private = out / "public", out / "private"
    reports, keys, forms = [], [], []
    # Distinct IDs make a completed CSV from another packet fail validation,
    # even when both packets cover a single case with identical gold point IDs.
    packet_id = secrets.token_hex(8)
    for j, (c, i, arm, status, report, cost) in enumerate(rows, 1):
        bid = f"R{j:04d}-{packet_id}"
        reports.append(
            {
                "blind_id": bid,
                "case_id": c,
                "question": qmap[c],
                "status": status,
                "report": report,
            }
        )
        keys.append(
            dict(blind_id=bid, case_id=c, repeat=i, arm=arm, status=status, **cost)
        )
        if status == "ok":
            forms.append(
                [bid, c, "|".join(p["id"] for p in gold[c]), "", "", "", "", ""]
            )
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("Refusing to overwrite an existing packet")
    out.mkdir(parents=True, exist_ok=True)
    public.mkdir()
    private.mkdir(mode=0o700)
    write_rows(public / "reports.jsonl", reports)
    write_rows(public / "reference.jsonl", refs)
    write_rows(private / "blind-key.jsonl", keys)
    for name in ("rater1", "rater2"):
        with (public / f"{name}.csv").open("x", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(CSV_FIELDS)
            w.writerows(forms)
    (public / "评分说明.txt").write_text(REVIEW, encoding="utf-8")
    write_json(
        private / "manifest.json",
        {
            "schema_version": 3 if team_pair else (1 if intermediate is None else 2),
            "data_hashes": hashes,
            "artifacts": {x: digest(out / x) for x in SEALED},
            "conditions": {k: old[k] for k in MATCH},
            "runs": provenance,
        },
    )


def read_ratings(paths, keys, gold):
    if len({Path(x).resolve() for x in paths}) != len(paths):
        raise ValueError("Duplicate rater path")
    success = {bid for bid, k in keys.items() if k["status"] == "ok"}
    ratings = defaultdict(list)
    for path in paths:
        seen = set()
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if not set(CSV_FIELDS) <= set(reader.fieldnames or []):
                raise ValueError("Invalid rating CSV header")
            for r in reader:
                bid = r["blind_id"]
                if bid not in success or bid in seen or r["reviewed"].strip() != "1":
                    raise ValueError(f"Incomplete, duplicate or unknown review: {bid}")
                cid = keys[bid]["case_id"]
                valid = [p["id"] for p in gold[cid]]
                covered = (
                    r["covered_ids"].strip().split("|")
                    if r["covered_ids"].strip()
                    else []
                )
                if (
                    cid != r["case_id"]
                    or "|".join(valid) != r["possible_point_ids"]
                    or not set(covered) <= set(valid)
                    or len(set(covered)) != len(covered)
                ):
                    raise ValueError(f"Invalid review identity or point IDs: {bid}")
                n, m = int(r["claims_total"]), int(r["claims_supported"])
                if not 0 <= m <= n:
                    raise ValueError(f"Invalid claim counts: {bid}")
                ratings[bid].append((len(covered) / len(valid), m / n if n else None))
                seen.add(bid)
        if seen != success:
            raise ValueError("Missing reviews for successful reports")
    return ratings


def average(values):
    present = [v for v in values if v is not None]
    return statistics.mean(present) if present else None


def summary(values):
    return {k: average(r[k] for r in values) for k in values[0]}


def score(data, packet, raters=()):
    meta = read_json(packet / "private" / "manifest.json")
    arms = packet_arms(meta)
    if meta["data_hashes"] != data_hashes(data) or meta["artifacts"] != {
        x: digest(packet / x) for x in SEALED
    }:
        raise ValueError(
            "Data, blind key or reviewed reports/reference changed after packing"
        )
    keyrows = list(lines(packet / "private" / "blind-key.jsonl"))
    keys = {r["blind_id"]: r for r in keyrows}
    cids, repeats = meta["conditions"]["cases"], meta["conditions"]["repeats"]
    trials = {(r["case_id"], r["repeat"], r["arm"]) for r in keyrows}
    expected = {(c, i, a) for c in cids for i in range(1, repeats + 1) for a in arms}
    if len(keys) != len(keyrows) or len(keyrows) != len(expected) or trials != expected:
        raise ValueError(
            "Blind key does not contain exactly one row per case, repeat and arm"
        )
    _, docs = load_data(data)
    grades = read_ratings(raters, keys, read_gold(data, docs))
    cells = defaultdict(list)
    for bid, r in keys.items():
        ok = int(r["status"] == "ok")
        vals = dict(
            completion=ok,
            **{k: r[k] for k in ("seconds", "searches", "model_calls", "tokens")},
        )
        if raters:
            vals.update(
                coverage_all=average(g[0] for g in grades[bid]) if ok else 0.0,
                support_completed=average(g[1] for g in grades[bid]),
            )
        cells[r["case_id"], r["arm"]].append(vals)
    per_case = [{"case_id": c, **{a: summary(cells[c, a]) for a in arms}} for c in cids]
    result = {
        "case_count": len(cids),
        "attempts": len(keyrows),
        "rater_count": len(raters),
        "conditions": meta["conditions"],
        "runs": meta["runs"],
        "per_case": per_case,
        "arms": {a: summary([row[a] for row in per_case]) for a in arms},
    }
    den = {}
    for a in arms:
        group = [r for c in cids for r in cells[c, a]]
        den[a] = {
            "attempts": len(group),
            "completed": sum(r["completion"] for r in group),
            "attempts_with_complete_tokens": sum(
                r["tokens"] is not None for r in group
            ),
            "cases_with_complete_tokens": sum(
                c[a]["tokens"] is not None for c in per_case
            ),
        }
        if raters:
            den[a].update(
                cases_for_coverage=len(cids),
                reports_with_scorable_claims=sum(
                    r["support_completed"] is not None for r in group
                ),
                cases_with_scorable_claims=sum(
                    c[a]["support_completed"] is not None for c in per_case
                ),
            )
    result["denominators"] = den
    result["complete_token_attempts"] = sum(
        d["attempts_with_complete_tokens"] for d in den.values()
    )
    if raters:
        paired = {}
        # Newer minus earlier, including all six unique pairs in a four-arm packet.
        # For the historical three-arm order this also preserves the serialized output.
        for a, b in combinations(reversed(arms), 2):
            diffs = [c[a]["coverage_all"] - c[b]["coverage_all"] for c in per_case]
            paired[f"{a}_vs_{b}"] = {
                "first_arm": a,
                "second_arm": b,
                "mean_delta": average(diffs),
                "cases": len(diffs),
                "wins": sum(x > 1e-9 for x in diffs),
                "ties": sum(abs(x) <= 1e-9 for x in diffs),
                "losses": sum(x < -1e-9 for x in diffs),
            }
        result["paired_case_coverage"] = paired
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(required=True, dest="operation")
    pack_cli = subs.add_parser(
        "pack", help="Create separate public and private coordinator folders"
    )
    for flag in ("data", "legacy", "new", "out"):
        pack_cli.add_argument("--" + flag, type=Path, required=True)
    layout = pack_cli.add_mutually_exclusive_group()
    layout.add_argument(
        "--team-pair",
        action="store_true",
        help="Blind two paired runs together (legacy single/v3 and strong single/v4)",
    )
    layout.add_argument(
        "--intermediate",
        type=Path,
        help="Optional matching --only-arm multi run between the legacy and new versions",
    )
    score_cli = subs.add_parser(
        "score", help="Aggregate cost and any independently completed score sheets"
    )
    for flag in ("data", "pack", "out"):
        score_cli.add_argument("--" + flag, type=Path, required=True)
    score_cli.add_argument("--rater", type=Path, action="append", default=[])
    a = p.parse_args()
    if a.operation == "pack":
        pack(
            a.data,
            a.legacy,
            a.new,
            a.out,
            intermediate=a.intermediate,
            team_pair=a.team_pair,
        )
    else:
        if a.out.resolve().is_relative_to((a.pack / "public").resolve()):
            raise ValueError(
                "Do not write unblinded results into the public rating packet"
            )
        result = score(a.data, a.pack, a.rater)
        a.out.parent.mkdir(parents=True, exist_ok=True)
        write_json(a.out, result)
        print(json.dumps(result["arms"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
