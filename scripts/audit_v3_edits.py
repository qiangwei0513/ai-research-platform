"""Recheck the final run's evidence chain and preserved editorial changes, without gold or model calls."""

from collections import Counter
from pathlib import Path
import argparse
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent-service"))
from research.factual_editor import accepted_edit
from research.numeric_evidence import numeric_hints
from research.schemas import SearchBundle
from research.writer_agent import plain_text, prepare_sources


def audit(data, run):
    q = {
        x["id"]: x["question"]
        for x in map(json.loads, (data / "cases.jsonl").read_text().splitlines())
    }
    instruction = json.loads((run / "manifest.json").read_text())["report_instruction"]
    stats = Counter()
    by_case = []
    for r in map(json.loads, (run / "raw.jsonl").read_text().splitlines()):
        if r["arm"] != "multi":
            raise ValueError("expected a multi-Agent-only run")
        stats["attempts"] += 1
        if r["status"] != "ok":
            continue
        stats["successful"] += 1
        bundle = SearchBundle.model_validate(r["details"]["search"])
        docs = prepare_sources(bundle)
        question = q[r["case_id"]] + "\n" + instruction
        hints = numeric_hints(question, docs)
        ledger = bundle.evidence_review
        for e in ledger.records:
            assert 1 <= e.source_id <= len(docs) and any(
                e.quote in x for x in docs[e.source_id - 1]["snippets"]
            )
            stats["verified_evidence_excerpts"] += 1
        proof = bundle.editor_review
        assert proof is not None
        ms = r["details"]["messages"]
        assert all(m["version"] == "3.0" for m in ms)
        assert [m["kind"] for m in ms[-5:]] == [
            "evidence.collected",
            "evidence.ready",
            "draft.proposed",
            "draft.reviewed",
            "report.drafted",
        ]
        assert set(ms[-5]["parents"]) == {
            m["message_id"] for m in ms if m["kind"] == "search.returned"
        }
        assert all(b["parents"] == [a["message_id"]] for a, b in zip(ms[-5:], ms[-4:]))
        stats[
            "editor_reviewed" if proof.status == "reviewed" else "editor_unavailable"
        ] += 1
        stats["reports_with_accepted_edits"] += bool(proof.edits)
        stats["rejected_edits"] += proof.rejected
        assert {e.section for e in proof.edits} == set(proof.prior_sections)
        for edit in proof.edits:
            assert accepted_edit(edit, question, docs, hints)
            assert plain_text(edit.replacement.strip()) in r["report"]
            assert proof.prior_sections[edit.section].text.strip()
            stats["accepted_edits"] += 1
            stats["accepted_edits_with_arithmetic"] += bool(edit.expression.strip())
        by_case.append(
            {
                "case_id": r["case_id"],
                "repeat": r["repeat"],
                "review": proof.status,
                "accepted": len(proof.edits),
                "rejected": proof.rejected,
            }
        )
    return {
        "counts": {
            k: stats[k]
            for k in (
                "attempts",
                "successful",
                "verified_evidence_excerpts",
                "editor_reviewed",
                "editor_unavailable",
                "reports_with_accepted_edits",
                "accepted_edits",
                "rejected_edits",
                "accepted_edits_with_arithmetic",
            )
        },
        "per_case": by_case,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("请勿关闭断言。")
    print(json.dumps(audit(args.data, args.run), indent=2, ensure_ascii=False))
