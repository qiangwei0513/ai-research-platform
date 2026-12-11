"""Build human-readable paired Markdown files from one complete evaluation run."""

import argparse
import json
from pathlib import Path


def read_rows(path):
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf8").splitlines()
        if line.strip()
    ]


def render(data, run, out):
    cases = {r["id"]: r for r in read_rows(data / "cases.jsonl")}
    rows = read_rows(run / "raw.jsonl")
    spec = json.loads((run / "manifest.json").read_text(encoding="utf8"))
    expected = {
        (cid, rep, arm)
        for cid in spec["cases"]
        for rep in range(1, spec["repeats"] + 1)
        for arm in ("single", "multi")
    }
    keys = {(r["case_id"], r["repeat"], r["arm"]) for r in rows}
    if keys != expected or len(rows) != len(expected):
        raise ValueError("Only complete paired runs can be published.")
    out.mkdir(parents=True, exist_ok=True)
    index = [
        "# 单／多 Agent 报告原文",
        "",
        f"模型 `{spec['model']}`，共 {len(spec['cases'])} 题、{len(rows)} 次尝试。每页按重复编号和组别排版。原始响应见上级目录 raw.jsonl。",
        "",
    ]
    for cid in sorted(spec["cases"]):
        c = cases[cid]
        page = [
            f"# {cid} · {c['category']}",
            "",
            c["question"],
            "",
            "[返回报告索引](README.md)",
            "",
        ]
        for r in sorted(
            (r for r in rows if r["case_id"] == cid),
            key=lambda r: (r["repeat"], r["arm"] != "single"),
        ):
            label = {"single": "单 Agent", "multi": "多 Agent"}[r["arm"]]
            page.extend(
                [
                    f"## 第 {r['repeat']} 次 · {label}",
                    "",
                    f"状态 `{r['status']}`，耗时 {r['duration_s']:.1f} 秒，模型调用 {r['model_calls']} 次，检索 {r['search_queries']} 次。",
                    "",
                ]
            )
            if r["status"] == "ok":
                # Demote model-independent section headings, preserve the model's wording and citations.
                page.extend(
                    line.replace("# ", "### ", 1) if line.startswith("#") else line
                    for line in r["report"].splitlines()
                )
            else:
                page.append(
                    f"未生成报告。错误记录为 `{json.dumps(r['error'], ensure_ascii=False)}`。"
                )
            page.append("")
        (out / f"{cid}.md").write_text("\n".join(page).rstrip("\n") + "\n", encoding="utf8")
        index.append(f"- [{cid}　{c['question']}]({cid}.md)")
    (out / "README.md").write_text("\n".join(index) + "\n", encoding="utf8")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--data", type=Path, default=Path(__file__).resolve().parents[1] / "eval"
    )
    opts = p.parse_args()
    render(opts.data, opts.run, opts.out)
