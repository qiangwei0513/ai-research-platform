"""离线回放 v4 多 Agent 的归档成稿。只读取原始运行记录和 cases.jsonl。"""

import argparse
import hashlib
import json
import re
from html import unescape
from pathlib import Path

from research.schemas import ReportDraft, ReportSection, SearchBundle
from research.writer_agent import prepare_sources, render_report

from .corpus import lines
from .run import REPORT_INSTRUCTION

SECTIONS = (
    ("conclusion", "结论"),
    ("analysis", "分析"),
    ("applicability", "适用条件"),
    ("limitations", "局限与资料缺口"),
)


def restore_draft(report, sources, bundle):
    """Undo the renderer's escaping, then let the renderer authenticate the full format."""
    sections = {}
    remaining = report
    titles = [name for _, name in SECTIONS] + ["搜索状态说明"]
    for i, (key, _) in enumerate(SECTIONS):
        _, start, remaining = remaining.partition(f"## {titles[i]}\n\n")
        block, end, suffix = remaining.partition(f"\n\n## {titles[i + 1]}\n\n")
        text, sep, links = block.rpartition("\n\n")
        if not (start and end and sep):
            raise ValueError("归档报告的节标题或引文格式不完整")
        # plain_text doubles literal backslashes before escaping punctuation.
        text = unescape(re.sub(r"\\(.)", r"\1", text))
        ids = [int(x) for x in re.findall(r"\[(\d+)\]\(<[^<>\s]+>\)", links)]
        sections[key] = ReportSection(text=text, source_ids=ids)
        remaining = end + suffix
    draft = ReportDraft(**sections)
    if render_report(draft, sources, bundle).encode("utf-8") != report.encode("utf-8"):
        raise ValueError("重新渲染与归档报告不逐字节一致，拒绝回放")
    return draft


def prepare(run, data):
    raw_cases = (data / "cases.jsonl").read_bytes()
    questions = {}
    for line in raw_cases.splitlines():
        if not line.strip():
            continue
        case = json.loads(line)
        cid, question = case["id"], case["question"]
        if cid in questions or not isinstance(question, str) or not question.strip():
            raise ValueError("重复题号或空问题")
        questions[cid] = question
    expected = None
    instruction = REPORT_INSTRUCTION
    manifest = run / "manifest.json"
    if manifest.is_file():
        meta = json.loads(manifest.read_bytes())
        if meta.get("team_pair") is not True or meta["repeats"] != 1:
            raise ValueError("只支持每题一次的 v4 team-pair 归档")
        if meta["cases_sha256"] != hashlib.sha256(raw_cases).hexdigest():
            raise ValueError("冻结问题文件与生成时的哈希不一致")
        instruction = meta["report_instruction"]
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("运行清单缺少有效的报告写作指令")
        expected = set(meta["cases"])
        if len(expected) != len(meta["cases"]) or not expected <= questions.keys():
            raise ValueError("运行清单的题号重复或未知")

    prepared = {}
    for row in lines(run / "raw.jsonl"):
        if row["arm"] == "single":
            continue
        cid = row["case_id"]
        if (
            row["arm"] != "multi"
            or cid in prepared
            or cid not in questions
            or row.get("repeat", 1) != 1
        ):
            raise ValueError(f"{cid} 的实验臂、题号或重复次数不合法")
        if row["status"] == "failed":
            prepared[cid] = (row, None)
            continue
        if row["status"] != "ok":
            raise ValueError(f"{cid} 的交付状态不合法")
        bundle = SearchBundle.model_validate(row["details"]["search"])
        if bundle.team_evidence is None:
            raise ValueError(f"{cid} 缺少 v4 团队证据")
        sources = prepare_sources(bundle)
        try:
            draft = restore_draft(row["report"], sources, bundle)
        except ValueError as exc:
            raise ValueError(f"{cid} 归档核验失败，{exc}") from exc
        question = questions[cid] + "\n" + instruction
        prepared[cid] = (row, (draft, question, sources, bundle))
    if not prepared or (expected is not None and prepared.keys() != expected):
        raise ValueError("未找到多 Agent 记录或运行清单与归档题号不符")
    return prepared


def replay(run, data, out, *, reviewer=None):
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"拒绝覆盖 {out}")
    # Verify every archived delivery before invoking the first review or creating a file.
    prepared = prepare(run, data)
    encoded = []
    for cid, (row, material) in prepared.items():
        result = {
            "case_id": cid,
            "status": row["status"],
            "original_sha256": None,
            "changed": False,
            "audit": {},
            "report": None,
        }
        if material is None:
            result["error"] = row.get("error")
        else:
            if reviewer is None:
                from research.delivery_review import review_delivery

                reviewer = review_delivery
            draft, question, sources, bundle = material
            team = bundle.team_evidence
            reviewed, audit = reviewer(
                draft, question, sources, team.passages, [team.answers, team.checks]
            )
            report = render_report(reviewed, sources, bundle)
            result.update(
                original_sha256=hashlib.sha256(
                    row["report"].encode("utf-8")
                ).hexdigest(),
                changed=report != row["report"],
                audit=audit,
                report=report,
            )
        encoded.append(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as handle:
        handle.writelines(encoded)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run", type=Path, required=True, help="v4 新版运行目录，含 raw.jsonl"
    )
    parser.add_argument(
        "--data", type=Path, required=True, help="冻结问题目录，仅使用 cases.jsonl"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="新的回放 JSONL 路径，不覆盖现有文件"
    )
    args = parser.parse_args(argv)
    try:
        replay(args.run, args.data, args.out)
    except (OSError, TypeError, KeyError, ValueError) as exc:
        parser.exit(2, f"回放失败，{exc}\n")


if __name__ == "__main__":
    main()
