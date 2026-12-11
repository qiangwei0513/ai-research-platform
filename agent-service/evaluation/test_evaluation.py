import asyncio
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evaluation.blind import prepare
from evaluation.corpus import FrozenSearch, digest, load_data
from evaluation.score import evaluate


class Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run = self.root / "run"
        self.run.mkdir()
        self.data = self.root / "data"
        self.data.mkdir()
        self.packet = self.root / "packet"
        self.write(
            self.data / "cases.jsonl",
            [{"id": "Q1", "question": "晚间入馆如何？", "category": "跨源"}],
        )
        self.docs = [
            {
                "case_id": "Q1",
                "id": i,
                "url": f"https://q14.example/{i}",
                "title": t,
                "text": b,
            }
            for i, t, b in (
                ("d2", "晚间入馆", "仅周一"),
                ("d1", "晚间入馆", "仅周一"),
                ("d3", "其他", "无记录"),
                ("d4", "教室", "座位"),
            )
        ]
        self.write(self.data / "corpus.jsonl", self.docs)
        self.write(
            self.data / "gold.jsonl",
            [
                {
                    "case_id": "Q1",
                    "points": [{"id": "p1", "text": "仅周一", "sources": ["d1"]}],
                }
            ],
        )
        (self.run / "manifest.json").write_text(
            json.dumps(
                {
                    "cases_sha256": digest(self.data / "cases.jsonl"),
                    "corpus_sha256": digest(self.data / "corpus.jsonl"),
                    "cases": ["Q1"],
                    "repeats": 1,
                }
            )
        )
        self.outputs = [
            {
                "case_id": "Q1",
                "repeat": 1,
                "arm": arm,
                "status": status,
                "report": r,
                "duration_s": 1,
                "search_queries": 1,
                "model_calls": 2,
                "usage": {
                    "usage_complete": False,
                    "input_tokens": None,
                    "output_tokens": None,
                },
            }
            for arm, status, r in (
                ("single", "failed", ""),
                ("multi", "ok", "周一晚间开放。"),
            )
        ]
        self.write(self.run / "raw.jsonl", self.outputs)

    def write(self, path, rows):
        path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
            encoding="utf8",
        )

    def test_rank_budget_and_document_validation(self):
        _, groups = load_data(self.data)
        f = FrozenSearch(groups["Q1"], budget=2)
        self.assertEqual(
            [d["url"] for d in asyncio.run(f("晚间入馆"))["results"]],
            ["https://q14.example/d1", "https://q14.example/d2"],
        )
        self.assertEqual(asyncio.run(f("nonmatching"))["count"], 0)
        with self.assertRaises(ValueError):
            asyncio.run(f("晚间"))
        self.assertEqual(f.denied, 1)
        self.write(self.data / "corpus.jsonl", self.docs + self.docs[:1])
        with self.assertRaises(ValueError):
            load_data(self.data)

    def test_blind_and_score(self):
        prepare(self.data, self.run, self.packet, seed=23)
        self.assertNotIn('"arm"', (self.packet / "reports.jsonl").read_text())
        before = evaluate(self.data, self.run)
        self.assertEqual(before["arms"]["single"]["completion"], 0)
        self.assertIsNone(before["arms"]["multi"]["tokens"])
        self.assertNotIn("coverage_all", before["arms"]["multi"])
        with self.assertRaises(ValueError):
            evaluate(self.data, self.run, [self.packet / "rater1.csv"])
        for name in ("rater1", "rater2"):
            path = self.packet / f"{name}.csv"
            with path.open(encoding="utf-8-sig") as f:
                tab = list(csv.DictReader(f))
            self.assertEqual(len(tab), 1)
            tab[0].update(
                covered_ids="p1" if name == "rater1" else "",
                reviewed="1",
                claims_total="2",
                claims_supported="1",
            )
            with path.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=tab[0])
                w.writeheader()
                w.writerows(tab)
        after = evaluate(
            self.data,
            self.run,
            [self.packet / "rater1.csv", self.packet / "rater2.csv"],
        )
        self.assertEqual(
            after["paired_case_coverage"]["mean_delta_multi_minus_single"], 0.5
        )
        self.assertEqual(after["arms"]["multi"]["support_completed"], 0.5)
        self.assertIsNone(after["arms"]["single"]["support_completed"])
        self.assertEqual(after["arms"]["single"]["coverage_all"], 0)
        self.assertEqual(after["rater_count"], 2)
        self.assertEqual(
            after["denominators"]["single"]["reports_with_scorable_claims"], 0
        )
        self.assertEqual(
            after["denominators"]["multi"]["cases_with_scorable_claims"], 1
        )

    def test_empty_gold_sources_are_rejected(self):
        self.write(
            self.data / "gold.jsonl",
            [
                {
                    "case_id": "Q1",
                    "points": [{"id": "p1", "text": "周一", "sources": []}],
                }
            ],
        )
        with self.assertRaises(ValueError):
            prepare(self.data, self.run, self.packet)

    def test_incomplete_pair(self):
        self.write(self.run / "raw.jsonl", self.outputs[:1])
        with self.assertRaises(ValueError):
            prepare(self.data, self.run, self.packet)

    def test_generate_without_gold_and_resume(self):
        from evaluation.run import execute, options

        class Fake:
            def __init__(self, data):
                self.data = data

            def model_dump(self, **kw):
                return self.data

        async def fake_single(q, n):
            from research.web_search import fetch_web_results

            await fetch_web_results("晚间")
            return "单", {}

        async def fake_multi(q):
            from research.web_search import fetch_web_results

            await fetch_web_results("晚间")
            return Fake({"result": "多"})

        args = options().parse_args(
            [
                "--data",
                str(self.data),
                "--out",
                str(self.root / "generation"),
                "--repeats",
                "1",
                "--parallel",
                "2",
                "--model",
                "test",
            ]
        )
        (self.data / "gold.jsonl").unlink()
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "test"}),
            patch("evaluation.engines.generate_single", fake_single),
            patch("research.workflow.run_research_workflow", fake_multi),
        ):
            asyncio.run(execute(args))
            args.resume = True
            asyncio.run(execute(args))
        rows = [
            json.loads(line)
            for line in (args.out / "raw.jsonl").read_text().splitlines()
        ]
        self.assertEqual({r["arm"] for r in rows}, {"single", "multi"})
        self.assertEqual(len(rows), 2)
        self.assertTrue(
            all(r["status"] == "ok" and r["search_queries"] == 1 for r in rows)
        )
