"""Exercise archival round trips without any model, gold, corpus, or actual run."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from research.schemas import ReportDraft, ReportSection, SearchBundle, SearchSource
from research.team_evidence import (
    CompositionReview,
    Memo,
    TeamEvidence,
    evidence_passages,
)
from research.writer_agent import prepare_sources, render_report

from evaluation.replay_delivery import main, replay


class ReplayTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.run_dir, self.data, self.out = (
            base / "new",
            base / "data",
            base / "audit" / "replay.jsonl",
        )
        self.run_dir.mkdir()
        self.data.mkdir()
        cases = self.data / "cases.jsonl"
        cases.write_text(
            '{"id":"S1","question":"合成问题？"}\n{"id":"S2","question":"第二题？"}\n',
            encoding="utf-8",
        )
        self.meta = {
            "report_instruction": "仅按材料撰写。",
            "team_pair": True,
            "cases": ["S1", "S2"],
            "repeats": 1,
            "cases_sha256": hashlib.sha256(cases.read_bytes()).hexdigest(),
        }
        self.bundle = SearchBundle(
            goal="synthetic",
            status="partial",
            tasks=[
                {"query": "x", "reason": "a", "status": "empty"},
                {"query": "y", "reason": "b", "status": "failed"},
            ],
            sources=[
                SearchSource(
                    title="名称 [A&B]\n标题",
                    url=f"https://example.invalid/item({i})",
                    snippets=[f"证据{i}。"],
                    queries=["x"],
                )
                for i in range(2)
            ],
        )
        self.sources = prepare_sources(self.bundle)
        self.team = TeamEvidence(
            passages=evidence_passages(self.sources),
            answers=Memo(
                findings=[{"point": "选项", "answer": "有出处。", "evidence_ids": [1]}]
            ),
            checks=Memo(available=False),
            composition=CompositionReview(
                retried=False,
                initial_problems=[],
                selected="first",
                repaired_sections=[],
            ),
        )
        self.bundle.team_evidence = self.team
        self.draft = ReportDraft(
            conclusion=ReportSection(
                text="摘要 \\ * [] | < > & &lt; (1) _!.", source_ids=[2, 1]
            ),
            analysis=ReportSection(
                text="第一段\n\n## 伪标题\n\n第二段 [1](脚注)", source_ids=[1]
            ),
            applicability=ReportSection(text="只限这个样本。", source_ids=[]),
            limitations=ReportSection(text="未给定边界。", source_ids=[2]),
        )
        self.original = render_report(self.draft, self.sources, self.bundle)
        self.rows = [
            {"arm": "single", "case_id": "S1", "status": "ok", "report": "ignored"},
            {
                "arm": "multi",
                "case_id": "S1",
                "repeat": 1,
                "status": "ok",
                "report": self.original,
                "details": {"search": self.bundle.model_dump(mode="json")},
            },
            {
                "arm": "multi",
                "case_id": "S2",
                "repeat": 1,
                "status": "failed",
                "error": {"stage": "writer"},
            },
        ]
        self.write_archive()

    def write_archive(self):
        (self.run_dir / "manifest.json").write_text(
            json.dumps(self.meta), encoding="utf-8"
        )
        (self.run_dir / "raw.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in self.rows), encoding="utf-8"
        )

    def test_replay_keeps_archive_and_failed_attempt(self):
        raw = self.run_dir / "raw.jsonl"
        before = raw.read_bytes()
        revised = self.draft.model_copy(deep=True)
        revised.analysis.text = "复核后的答案。"
        review = Mock(return_value=(revised, {"edited": ["analysis"]}))
        replay(self.run_dir, self.data, self.out, reviewer=review)
        review.assert_called_once_with(
            self.draft,
            "合成问题？\n仅按材料撰写。",
            self.sources,
            self.team.passages,
            [self.team.answers, self.team.checks],
        )
        ok, failed = [json.loads(line) for line in self.out.read_bytes().splitlines()]
        self.assertEqual(
            ok["original_sha256"], hashlib.sha256(self.original.encode()).hexdigest()
        )
        self.assertTrue(ok["changed"])
        self.assertEqual(ok["audit"], {"edited": ["analysis"]})
        self.assertEqual(
            ok["report"], render_report(revised, self.sources, self.bundle)
        )
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error"], {"stage": "writer"})
        self.assertFalse(failed["changed"])
        self.assertIsNone(failed["original_sha256"])
        self.assertIsNone(failed["report"])
        self.assertEqual(raw.read_bytes(), before)

    def test_cli_round_trip_with_no_change_and_no_overwrite(self):
        stub = SimpleNamespace(
            review_delivery=lambda draft, *_: (draft, {"checked": True})
        )
        args = [
            "--run",
            str(self.run_dir),
            "--data",
            str(self.data),
            "--out",
            str(self.out),
        ]
        with patch.dict("sys.modules", {"research.delivery_review": stub}):
            main(args)
        before = self.out.read_bytes()
        self.assertFalse(json.loads(before.splitlines()[0])["changed"])
        with self.assertRaises(FileExistsError):
            replay(self.run_dir, self.data, self.out, reviewer=Mock())
        self.assertEqual(self.out.read_bytes(), before)

    def test_late_tampering_stops_entire_replay_before_reviews(self):
        self.rows[2] = {**self.rows[1], "case_id": "S2", "report": self.original + "\n"}
        self.write_archive()
        reviewer = Mock()
        with self.assertRaisesRegex(ValueError, "S2.*逐字节"):
            replay(self.run_dir, self.data, self.out, reviewer=reviewer)
        reviewer.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_reject_mismatched_links_and_non_v4_runs(self):
        self.rows[1]["report"] = self.original.replace("item(1)", "item(99)", 1)
        self.write_archive()
        with self.assertRaisesRegex(ValueError, "逐字节"):
            replay(self.run_dir, self.data, self.out, reviewer=Mock())
        self.meta["team_pair"] = False
        self.write_archive()
        with self.assertRaisesRegex(ValueError, "team-pair"):
            replay(self.run_dir, self.data, self.out, reviewer=Mock())

    def test_reject_changed_case_file_or_missing_trial(self):
        self.rows.pop()
        self.write_archive()
        with self.assertRaisesRegex(ValueError, "清单"):
            replay(self.run_dir, self.data, self.out, reviewer=Mock())
        (self.data / "cases.jsonl").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "哈希"):
            replay(self.run_dir, self.data, self.out, reviewer=Mock())


if __name__ == "__main__":
    unittest.main()
