import asyncio
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from .corpus import digest, lines
from .run import execute, options
from .version_comparison import ARMS, MATCH, pack, score, write_json, write_rows


class Comparison(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data, self.old, self.new = [self.root / x for x in ("data", "old", "new")]
        self.packet = self.root / "packet"
        for p in (self.data, self.old, self.new):
            p.mkdir()
        cases = ["Q1", "Q2"]
        write_rows(
            self.data / "cases.jsonl",
            [{"id": c, "category": "test", "question": f"{c} 问题"} for c in cases],
        )
        write_rows(
            self.data / "corpus.jsonl",
            [
                {
                    "case_id": c,
                    "id": "d",
                    "title": c,
                    "text": "固定材料",
                    "url": f"https://example.org/{c}",
                }
                for c in cases
            ],
        )
        write_rows(
            self.data / "gold.jsonl",
            [
                {
                    "case_id": c,
                    "points": [{"id": "p", "text": "测试用", "sources": ["d"]}],
                }
                for c in cases
            ],
        )
        self.man = {
            "schema_version": 1,
            "report_instruction": "报告写作要求",
            "sdk": "1",
            "model": "test",
            "api": "responses",
            "provider_host": "example.org",
            "cases_sha256": digest(self.data / "cases.jsonl"),
            "corpus_sha256": digest(self.data / "corpus.jsonl"),
            "cases": cases,
            "repeats": 2,
            "order_seed": 77,
            "parallel": 3,
            "model_call_cap": 12,
            "output_tokens_per_call_cap": 1024,
            "wall_clock_cap_s": 300,
            "query_cap": 3,
            "hits_per_query": 3,
            "hitl": False,
            "code_sha256": "a" * 64,
        }
        self.fresh = {
            **self.man,
            "parallel": 2,
            "order_seed": 91,
            "only_arm": "multi",
            "code_sha256": "b" * 64,
        }
        write_json(self.old / "manifest.json", self.man)
        write_json(self.new / "manifest.json", self.fresh)
        for folder in (self.old, self.new):
            rows = []
            for c in cases:
                for a in ("single", "multi") if folder == self.old else ["multi"]:
                    for i in (1, 2):
                        failed = (folder == self.new and c == "Q2") or (
                            a == "single" and c == "Q1" and i == 2
                        )
                        rows.append(
                            {
                                "case_id": c,
                                "arm": a,
                                "repeat": i,
                                "status": "failed" if failed else "ok",
                                "report": "" if failed else "一份报告",
                                "duration_s": 7 if failed else 1,
                                "search_queries": 1,
                                "model_calls": 2,
                                "usage": {
                                    "usage_complete": not failed,
                                    "input_tokens": None if failed else 11,
                                    "output_tokens": None if failed else 3,
                                },
                            }
                        )
            write_rows(folder / "raw.jsonl", rows)

    def make(self):
        pack(self.data, self.old, self.new, self.packet)

    def fill(self, path, *, reverse=False):
        key = {
            k["blind_id"]: k for k in lines(self.packet / "private" / "blind-key.jsonl")
        }
        with path.open(encoding="utf-8-sig", newline="") as f:
            r = csv.DictReader(f)
            names = r.fieldnames
            rows = list(r)
        for r in rows:
            k = key[r["blind_id"]]
            present = k["arm"] == "new_multi" or (
                k["arm"] == "legacy_multi" and k["case_id"] == "Q2"
            )
            if reverse:
                present = not present
            n = 0 if k["arm"] == "single" else 2
            r.update(
                reviewed="1",
                claims_total=str(n),
                claims_supported=str(n // 2),
                covered_ids="p" if present else "",
            )
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, names)
            w.writeheader()
            w.writerows(rows)

    def test_scores_match_by_case_and_repeat_across_failures(self):
        self.make()
        public = self.packet / "public"
        reports = list(lines(public / "reports.jsonl"))
        self.assertEqual(len(reports), 12)
        self.assertEqual(len({r["blind_id"] for r in reports}), 12)
        self.assertTrue(
            all(
                set(r) == {"blind_id", "case_id", "report", "question", "status"}
                for r in reports
            )
        )
        self.assertFalse((public / "blind-key.jsonl").exists())
        observed = score(self.data, self.packet)
        self.assertNotIn("paired_case_coverage", observed)
        self.assertEqual(observed["arms"]["new_multi"]["seconds"], 4)
        self.assertEqual(observed["arms"]["new_multi"]["tokens"], 14)
        self.assertEqual(
            observed["denominators"]["new_multi"]["attempts_with_complete_tokens"], 2
        )
        self.assertEqual(
            observed["denominators"]["new_multi"]["cases_with_complete_tokens"], 1
        )
        self.assertEqual(observed["runs"]["legacy"]["parallel"], 3)
        self.assertEqual(observed["runs"]["new"]["parallel"], 2)
        r1, r2 = public / "rater1.csv", public / "rater2.csv"
        self.fill(r1)
        result = score(self.data, self.packet, [r1])
        self.assertEqual(set(result["arms"]), set(ARMS))
        self.assertEqual(result["arms"]["new_multi"]["coverage_all"], 0.5)
        self.assertEqual(result["arms"]["new_multi"]["support_completed"], 0.5)
        self.assertEqual(result["per_case"][1]["new_multi"]["coverage_all"], 0)
        self.assertIsNone(result["arms"]["single"]["support_completed"])
        self.assertEqual(result["denominators"]["single"]["completed"], 3)
        first = result["paired_case_coverage"]["new_multi_vs_legacy_multi"]
        self.assertEqual(
            (first["wins"], first["ties"], first["losses"], first["mean_delta"]),
            (1, 0, 1, 0.0),
        )
        self.fill(r2, reverse=True)
        combined = score(self.data, self.packet, [r1, r2])
        self.assertEqual(combined["rater_count"], 2)
        self.assertEqual(combined["arms"]["new_multi"]["coverage_all"], 0.25)
        self.assertEqual(combined["arms"]["single"]["coverage_all"], 0.375)

    def test_manifest_and_matrix_mismatch_rejected(self):
        p = self.new / "manifest.json"
        for field in (*MATCH, "only_arm"):
            with self.subTest(field=field):
                p.write_text(json.dumps({**self.fresh, field: None}))
                with self.assertRaises(ValueError):
                    self.make()
        for bad in ("model", "model_call_cap"):
            p.write_text(json.dumps({k: v for k, v in self.fresh.items() if k != bad}))
            with self.assertRaises(ValueError):
                self.make()
        p.write_text(json.dumps(self.fresh))
        raw = self.new / "raw.jsonl"
        rows = list(lines(raw))
        raw.unlink()
        write_rows(raw, rows[:-1])
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            self.make()
        raw.unlink()
        write_rows(raw, rows + rows[:1])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.make()

    def test_no_overwrite_and_tamper_checks(self):
        self.make()
        with self.assertRaisesRegex(ValueError, "overwrite"):
            self.make()
        for f in (
            self.packet / "public" / "reports.jsonl",
            self.packet / "public" / "reference.jsonl",
            self.packet / "private" / "blind-key.jsonl",
            self.data / "gold.jsonl",
        ):
            with self.subTest(path=f):
                old = f.read_bytes()
                f.write_bytes(old + b"\n")
                with self.assertRaisesRegex(ValueError, "changed"):
                    score(self.data, self.packet)
                f.write_bytes(old)

    def test_bad_rating_rejected(self):
        self.make()
        r = self.packet / "public" / "rater1.csv"
        with self.assertRaisesRegex(ValueError, "review"):
            score(self.data, self.packet, [r])
        self.fill(r)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            score(self.data, self.packet, [r, r])
        original = r.read_text(encoding="utf-8-sig").splitlines()
        for replacement in (original[:-1], original + original[1:2]):
            r.write_text("\n".join(replacement), encoding="utf-8-sig")
            with self.assertRaises(ValueError):
                score(self.data, self.packet, [r])

    def test_ratings_from_another_packet_cannot_be_reused(self):
        self.make()
        path = self.packet / "public" / "rater1.csv"
        self.fill(path)
        self.packet = self.root / "second"
        self.make()
        with self.assertRaisesRegex(ValueError, "unknown review"):
            score(self.data, self.packet, [path])

    def test_cli_without_raters(self):
        cmd = [sys.executable, "-m", "evaluation.version_comparison"]
        subprocess.run(
            [
                *cmd,
                "pack",
                "--data",
                self.data,
                "--legacy",
                self.old,
                "--new",
                self.new,
                "--out",
                self.packet,
            ],
            check=True,
        )
        out = self.root / "score.json"
        subprocess.run(
            [*cmd, "score", "--data", self.data, "--pack", self.packet, "--out", out],
            check=True,
            capture_output=True,
        )
        self.assertEqual(json.loads(out.read_text())["attempts"], 12)

    def test_only_arm_generation_and_resume_offline(self):
        for arm in ("single", "multi"):
            target = self.root / f"gen-{arm}"
            args = options().parse_args(
                [
                    "--data",
                    str(self.data),
                    "--out",
                    str(target),
                    "--only-arm",
                    arm,
                    "--case",
                    "Q1",
                    "--repeats",
                    "1",
                ]
            )
            with (
                patch.dict("os.environ", {"OPENAI_API_KEY": "offline"}),
                patch(
                    "evaluation.engines.generate_multi",
                    new_callable=AsyncMock,
                    return_value=("完成", {}),
                ) as m,
                patch(
                    "evaluation.engines.generate_single",
                    new_callable=AsyncMock,
                    return_value=("完成", {}),
                ) as s,
            ):
                asyncio.run(execute(args))
                args.resume = True
                asyncio.run(execute(args))
            self.assertEqual(m.await_count, int(arm == "multi"))
            self.assertEqual(s.await_count, int(arm == "single"))
            self.assertEqual(
                [(r["arm"], r["status"]) for r in lines(target / "raw.jsonl")],
                [(arm, "ok")],
            )
            self.assertEqual(
                json.loads((target / "manifest.json").read_text())["only_arm"], arm
            )
