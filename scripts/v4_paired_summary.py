"""从四臂盲评 scores.json 生成按固定题集配对的覆盖率汇总。仅使用 Python 标准库。"""

import argparse
import hashlib
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from statistics import fmean

ROOT = Path(__file__).resolve().parents[1]
NEW = "new_multi"
CONTROLS = ("single", "strong_single", "legacy_multi")
ARMS = (NEW, *CONTROLS)
NAMES = {
    NEW: "新版多 Agent",
    "single": "原单 Agent",
    "strong_single": "强单 Agent",
    "legacy_multi": "旧版多 Agent",
}
SEED, RESAMPLES = 20261211, 10000
TIE_TOL = 1e-9  # 与评分器一致，单位为覆盖率（0 至 1）。
THRESHOLD_PP = 10


def require(condition, message):
    if not condition:
        raise ValueError(message)


def int_count(value, label, minimum=0):
    require(
        type(value) is int and value >= minimum, f"{label} 应为不小于 {minimum} 的整数"
    )
    return value


def numeric(value):
    return type(value) in (float, int) and math.isfinite(value)


def close(actual, expected):
    return numeric(actual) and math.isclose(actual, expected, abs_tol=1e-12, rel_tol=0)


def load_inputs(scores_path, cases_path):
    scores_data, cases_data = scores_path.read_bytes(), cases_path.read_bytes()
    scores = json.loads(scores_data)
    hashes = {
        name: hashlib.sha256(data).hexdigest()
        for name, data in (("scores_sha256", scores_data), ("cases_sha256", cases_data))
    }
    require(
        scores["conditions"]["cases_sha256"] == hashes["cases_sha256"],
        "cases.jsonl 的 SHA-256 与评分文件不符",
    )
    categories = {}
    for number, line in enumerate(cases_data.splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        cid, cat = row["id"], row["category"]
        require(
            isinstance(cid, str) and cid.strip() and cid not in categories,
            f"题目清单第 {number} 行缺少题号或题号重复",
        )
        require(isinstance(cat, str) and cat.strip(), f"{cid} 缺少题型")
        categories[cid] = cat
    return scores, categories, hashes


def validate(scores, categories):
    n = int_count(scores["case_count"], "case_count", 1)
    repeats = int_count(scores["conditions"]["repeats"], "repeats", 1)
    int_count(scores["rater_count"], "rater_count（需要已评分的数据）", 1)
    ids = scores["conditions"]["cases"]
    require(
        isinstance(ids, list)
        and len(ids) == len(categories) == n
        and set(ids) == set(categories),
        "评测清单和题型文件须包含同一完整题集",
    )
    rows = scores["per_case"]
    require(
        isinstance(rows, list)
        and len(rows) == n
        and {r["case_id"] for r in rows} == set(ids),
        "逐题评分缺题、重复或含未知题号",
    )
    require(
        set(scores["arms"]) == set(scores["denominators"]) == set(ARMS),
        "需要完整的 v4 四臂评分",
    )
    require(
        int_count(scores["attempts"], "attempts") == n * repeats * len(ARMS),
        "总尝试数不符",
    )
    for row in rows:
        require(set(row) == {"case_id", *ARMS}, f"{row['case_id']} 的实验臂不符")
    arms = {}
    for arm in ARMS:
        cells = [r[arm] for r in rows]
        completed, cases_with_tokens = 0, 0
        for row, cell in zip(rows, cells):
            label = f"{row['case_id']}/{arm}"
            comp, cov, tokens = (
                cell[k] for k in ("completion", "coverage_all", "tokens")
            )
            require(
                numeric(comp)
                and 0 <= comp <= 1
                and close(comp * repeats, round(comp * repeats)),
                f"{label} 完成比例不能还原到整次交付",
            )
            require(
                numeric(cov) and 0 <= cov <= min(1, comp + 1e-12),
                f"{label} 覆盖率不合法或未按失败记零",
            )
            require(
                tokens is None or (numeric(tokens) and tokens >= 0),
                f"{label} Token 值不合法",
            )
            completed += round(comp * repeats)
            cases_with_tokens += tokens is not None
        den = scores["denominators"][arm]
        expected = {
            "attempts": n * repeats,
            "completed": completed,
            "cases_for_coverage": n,
            "cases_with_complete_tokens": cases_with_tokens,
        }
        for key, value in expected.items():
            require(
                int_count(den[key], f"{arm}/{key}") == value,
                f"{arm}/{key} 与逐题数据不符",
            )
        known = int_count(
            den["attempts_with_complete_tokens"], f"{arm}/attempts_with_complete_tokens"
        )
        require(
            cases_with_tokens <= known <= cases_with_tokens * repeats,
            f"{arm} Token 分母不符",
        )
        cover = fmean(c["coverage_all"] for c in cells)
        require(
            close(scores["arms"][arm]["coverage_all"], cover)
            and close(scores["arms"][arm]["completion"], completed / (n * repeats)),
            f"{arm} 总覆盖率或完成比例与逐题数据不符",
        )
        arms[arm] = {
            **expected,
            "coverage_pct": 100 * cover,
            "attempts_with_complete_tokens": known,
            "attempts_with_unknown_tokens": n * repeats - known,
        }
    require(
        int_count(scores["complete_token_attempts"], "complete_token_attempts")
        == sum(a["attempts_with_complete_tokens"] for a in arms.values()),
        "Token 总分母不符",
    )
    return sorted(rows, key=lambda row: row["case_id"]), arms


def percentile(sorted_values, q):
    position = (len(sorted_values) - 1) * q
    i = math.floor(position)
    return sorted_values[i] + (position - i) * (
        sorted_values[math.ceil(position)] - sorted_values[i]
    )


def compare(scores, categories, *, seed=SEED, resamples=RESAMPLES):
    int_count(resamples, "重抽样次数", 1)
    rows, arms = validate(scores, categories)
    cases, strata = [], defaultdict(list)
    for row in rows:
        cid = row["case_id"]
        record = {
            "case_id": cid,
            "category": categories[cid],
            "coverage_pct": {a: 100 * row[a]["coverage_all"] for a in ARMS},
            "delta_pp": {
                a: 100 * (row[NEW]["coverage_all"] - row[a]["coverage_all"])
                for a in CONTROLS
            },
        }
        cases.append(record)
        strata[categories[cid]].append(record)
    groups = [strata[k] for k in sorted(strata)]
    rng = random.Random(seed)
    draws = {a: [] for a in CONTROLS}
    for _ in range(resamples):
        # 同一次抽样对三个比较使用相同的题，保留臂内配对及原始题型数量。
        sample = [g[rng.randrange(len(g))] for g in groups for _ in range(len(g))]
        for a in CONTROLS:
            draws[a].append(fmean(r["delta_pp"][a] for r in sample))
    pairs = {}
    for a in CONTROLS:
        diffs = [c["delta_pp"][a] for c in cases]
        wins = sum(d > 100 * TIE_TOL for d in diffs)
        losses = sum(d < -100 * TIE_TOL for d in diffs)
        ordered = sorted(draws[a])
        pairs[a] = {
            "case_count": len(diffs),
            "mean_delta_pp": fmean(diffs),
            "wins": wins,
            "ties": len(diffs) - wins - losses,
            "losses": losses,
            "descriptive_95_interval_pp": [
                percentile(ordered, q) for q in (0.025, 0.975)
            ],
            "new_completed": arms[NEW]["completed"],
            "control_completed": arms[a]["completed"],
            "attempts_per_arm": arms[a]["attempts"],
        }
    by_category = {
        name: {
            "case_count": len(group),
            "coverage_pct": {
                a: fmean(c["coverage_pct"][a] for c in group) for a in ARMS
            },
            "mean_delta_pp": {
                a: fmean(c["delta_pp"][a] for c in group) for a in CONTROLS
            },
        }
        for name, group in sorted(strata.items())
    }
    gate = {}
    for a in ("single", "strong_single"):
        p = pairs[a]
        meets_coverage = p["mean_delta_pp"] >= THRESHOLD_PP or close(
            p["mean_delta_pp"], THRESHOLD_PP
        )
        gate[a] = {
            "coverage_met": meets_coverage,
            "completion_met": p["new_completed"] >= p["control_completed"],
        }
    return {
        "case_count": len(cases),
        "repeats": scores["conditions"]["repeats"],
        "rater_count": scores["rater_count"],
        "attempts": scores["attempts"],
        "new_arm": NEW,
        "arms": arms,
        "comparisons": pairs,
        "gate": {
            "threshold_pp": THRESHOLD_PP,
            "by_control": gate,
            "passed": all(all(tests.values()) for tests in gate.values()),
        },
        "interval": {
            "method": "paired stratified case bootstrap; percentile, linear interpolation",
            "seed": seed,
            "resamples": resamples,
            "strata": "category",
            "unit": "case",
            "level": 0.95,
            "limitation": "仅描述固定小题集内按题型重抽样的波动，不能外推到题集以外。",
        },
        "tie_tolerance_pp": 100 * TIE_TOL,
        "by_category": by_category,
        "per_case": cases,
    }


def cell(value):
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def table(header, rows):
    return [
        "| " + " | ".join(map(cell, values)) + " |"
        for values in [header, ["---"] * len(header), *rows]
    ]


def render(data):
    pairs, gate, interval = (data[k] for k in ("comparisons", "gate", "interval"))
    verdict = "达到" if gate["passed"] else "未达到"
    out = [
        "# v4 固定题集配对比较",
        "",
        (
            f"**{verdict}预设门槛。** 新版多 Agent 相对原单 Agent 和强单 Agent 的平均覆盖率须各提高至少 "
            f"{gate['threshold_pp']} 个百分点，交付数均须不低于相应对照。门槛按未四舍五入的点估计判断，旧版多 Agent 仅作参照。"
        ),
        "",
        (
            f"共 {data['case_count']} 题，每臂每题 {data['repeats']} 次，共 {data['attempts']} 次尝试，"
            f"评分文件数为 {data['rater_count']}。失败尝试覆盖率记零，各题等权。差值均为新版多 Agent 减对照。"
        ),
        "",
        "## 配对结果",
        "",
    ]
    out += table(
        [
            "对照",
            "配对题数",
            "平均差（百分点）",
            "描述性 95% 区间（百分点）",
            "胜／平／负（题）",
            "新版交付／尝试",
            "对照交付／尝试",
        ],
        [
            [
                NAMES[a],
                p["case_count"],
                f"{p['mean_delta_pp']:+.2f}",
                " 至 ".join(f"{v:+.2f}" for v in p["descriptive_95_interval_pp"]),
                f"{p['wins']}／{p['ties']}／{p['losses']}",
                f"{p['new_completed']}／{p['attempts_per_arm']}",
                f"{p['control_completed']}／{p['attempts_per_arm']}",
            ]
            for a, p in pairs.items()
        ],
    )
    out += [
        "",
        (
            f"区间在每个题型内按题有放回抽样，保留同题的全部实验臂和各题型题数。共抽样 {interval['resamples']} 次，"
            f"随机种子为 {interval['seed']}，取 2.5% 和 97.5% 分位数。{interval['limitation']}"
            "题型内仅有一题时，该层在每次重抽样中保持不变。"
        ),
        "",
        "## 各臂覆盖率与计量完整性",
        "",
    ]
    out += table(
        [
            "实验臂",
            "全题平均覆盖率",
            "交付／尝试",
            "有完整 Token 记录的尝试",
            "Token 未知的尝试",
        ],
        [
            [
                NAMES[a],
                f"{v['coverage_pct']:.2f}%",
                f"{v['completed']}／{v['attempts']}",
                v["attempts_with_complete_tokens"],
                v["attempts_with_unknown_tokens"],
            ]
            for a, v in data["arms"].items()
        ],
    )
    out += ["", "## 各题型平均覆盖率及差值", ""]
    out += table(
        [
            "题型",
            "题数",
            *(NAMES[a] for a in ARMS),
            *(f"较{NAMES[a]}（百分点）" for a in CONTROLS),
        ],
        [
            [
                k,
                r["case_count"],
                *(f"{r['coverage_pct'][a]:.2f}%" for a in ARMS),
                *(f"{r['mean_delta_pp'][a]:+.2f}" for a in CONTROLS),
            ]
            for k, r in data["by_category"].items()
        ],
    )
    out += ["", "## 逐题覆盖率差值", ""]
    out += table(
        ["题号", "题型", *(f"较{NAMES[a]}（百分点）" for a in CONTROLS)],
        [
            [
                r["case_id"],
                r["category"],
                *(f"{r['delta_pp'][a]:+.2f}" for a in CONTROLS),
            ]
            for r in data["per_case"]
        ],
    )
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="在仓库根目录运行 python3 scripts/v4_paired_summary.py 即可按默认路径汇总。",
    )
    parser.add_argument(
        "--scores",
        type=Path,
        default=ROOT / "eval/results-v4/scores.json",
        help="四臂评分 JSON",
    )
    parser.add_argument(
        "--cases",
        type=Path,
        default=ROOT / "eval/holdout-v4/cases.jsonl",
        help="带 id 和 category 的固定题集 JSONL",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        help="输出 paired-summary.json 和 paired-summary.md，默认与评分文件同目录",
    )
    parser.add_argument(
        "--seed", type=int, default=SEED, help=f"分层重抽样随机种子，默认 {SEED}"
    )
    parser.add_argument(
        "--resamples",
        type=int,
        default=RESAMPLES,
        help=f"分层重抽样次数，默认 {RESAMPLES}",
    )
    args = parser.parse_args(argv)
    try:
        scores, categories, hashes = load_inputs(args.scores, args.cases)
        data = {
            **compare(scores, categories, seed=args.seed, resamples=args.resamples),
            "inputs": hashes,
        }
        folder = args.out_dir or args.scores.parent
        folder.mkdir(parents=True, exist_ok=True)
        outputs = (folder / "paired-summary.json", folder / "paired-summary.md")
        for p in outputs:
            require(
                p.resolve() not in {args.scores.resolve(), args.cases.resolve()},
                "输出路径与输入路径冲突",
            )
        outputs[0].write_text(
            json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        outputs[1].write_text(render(data), encoding="utf-8")
        print(*outputs, sep="\n")
    except (OSError, KeyError, ValueError, TypeError) as exc:
        parser.exit(2, f"汇总失败：{exc}\n")


if __name__ == "__main__":
    main()
