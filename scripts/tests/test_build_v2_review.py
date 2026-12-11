"""Exercise the offline reader on a synthetic, officially packed three-arm experiment."""

import csv
import json
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent-service"), str(ROOT / "scripts")]

import build_v2_review as reader
from evaluation import test_version_comparison as fixtures
from evaluation.version_comparison import pack, score, write_json


class PayloadParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.payload = ""
        self.active = False

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == "script":
            self.active = dict(attrs).get("id") == "data"

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False

    def handle_data(self, value):
        if self.active:
            self.payload += value


class ReviewTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.Comparison()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.root, self.packet = fixture.root, fixture.packet
        self.text = (
            '</script><img src=x onerror="alert(1)"> & [1](<https://example.org/Q1>)'
        )
        raw = fixture.old / "raw.jsonl"
        records = reader.rows(raw)
        for r in records:
            if r["status"] == "ok":
                r["report"] = self.text
        raw.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        fixture.make()
        self.sheet = self.packet / "public/rater1.csv"
        fixture.fill(self.sheet)
        with self.sheet.open(encoding="utf-8-sig", newline="") as f:
            r = csv.DictReader(f)
            header, reviews = r.fieldnames, list(r)
        with self.sheet.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, header)
            w.writeheader()
            w.writerows({**r, "notes": self.text} for r in reviews)
        self.sc = self.root / "score.json"
        write_json(self.sc, score(fixture.data, self.packet, [self.sheet]))

    def test_embedded_data_survive_html_and_failed_reports_have_no_grades(self):
        one = reader.load_suite("开发", self.packet, self.sc, [self.sheet], "")
        two = reader.load_suite("留出", self.packet, self.sc, [], "合成")
        parser = PayloadParser()
        parser.feed(reader.render([one, two]))
        self.assertNotIn("img", parser.tags)
        self.assertEqual(parser.tags.count("script"), 2)
        parsed, other = json.loads(parser.payload)
        trial = parsed["cases"][0]["trials"][0]
        self.assertEqual(other["label"], "留出")
        self.assertEqual(trial["single"]["grades"][0]["notes"], self.text)
        self.assertEqual(parsed["cases"][0]["documents"][0]["text"], "固定材料")
        self.assertEqual(trial["single"]["text"], self.text)
        self.assertIsNone(parsed["arms"]["single"]["support_completed"])
        self.assertEqual(
            parsed["denominators"]["single"]["reports_with_scorable_claims"], 0
        )
        failed = parsed["cases"][1]["trials"][0]["new_multi"]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["grades"], [])
        self.assertEqual(parsed["cases"][1]["metrics"]["new_multi"]["coverage_all"], 0)

    def test_one_page_can_compare_three_and_four_arms_with_distinct_version_labels(
        self,
    ):
        t = self.fixture
        middle = t.make_intermediate()
        p = t.root / "four"
        pack(t.data, t.old, t.new, p, intermediate=middle)
        t.packet = p
        rating = p / "public/rater1.csv"
        t.fill(rating)
        result = t.root / "four.json"
        write_json(result, score(t.data, p, [rating]))
        three = reader.load_suite(
            "三组", self.packet, self.sc, [self.sheet], "", {"new_multi": "第二次迭代"}
        )
        four = reader.load_suite("四组", p, result, [rating], "")
        parser = PayloadParser()
        parser.feed(reader.render([three, four]))
        left, right = json.loads(parser.payload)
        self.assertEqual(len(left["arm_labels"]), 3)
        self.assertEqual(left["arm_labels"]["new_multi"], "第二次迭代")
        self.assertEqual(right["arm_labels"]["new_multi"], "多 Agent v3")
        self.assertEqual(right["arm_labels"]["intermediate_multi"], "多 Agent v2")
        self.assertEqual(len(right["paired"]), 6)
        self.assertEqual(
            right["cases"][0]["trials"][0]["intermediate_multi"]["text"],
            "第二版合成报告",
        )
        with self.assertRaisesRegex(ValueError, "无效"):
            reader.load_suite(
                "三组", self.packet, self.sc, [], "", {"intermediate_multi": "不存在"}
            )

    def test_team_packet_shows_correct_four_systems_and_six_pairs(self):
        t = self.fixture
        run = t.make_team_run()
        t.packet = t.root / "team-four"
        pack(t.data, t.old, run, t.packet, team_pair=True)
        sheet = t.packet / "public/rater1.csv"
        t.fill(sheet)
        scores = t.root / "team-score.json"
        write_json(scores, score(t.data, t.packet, [sheet]))
        suite = reader.load_suite("新协作流程", t.packet, scores, [sheet], "")
        parser = PayloadParser()
        parser.feed(reader.render([suite]))
        (data,) = json.loads(parser.payload)
        self.assertEqual(
            list(data["arm_labels"].items()),
            [
                ("single", "单 Agent"),
                ("legacy_multi", "多 Agent v3"),
                ("strong_single", "强单 Agent"),
                ("new_multi", "多 Agent v4"),
            ],
        )
        self.assertEqual(len(data["paired"]), 6)
        self.assertEqual(
            data["cases"][0]["trials"][0]["strong_single"]["text"], "同一个模型独立完成"
        )

    def test_mixed_scores_and_modified_reports_rejected(self):
        result = reader.read(self.sc)
        result["per_case"][0]["single"]["seconds"] += 1
        wrong = self.root / "wrong.json"
        write_json(wrong, result)
        with self.assertRaisesRegex(ValueError, "seconds"):
            reader.load_suite("合成", self.packet, wrong, [self.sheet], "")
        with (self.packet / "public/reports.jsonl").open("a", encoding="utf-8") as f:
            f.write("\n")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            reader.load_suite("合成", self.packet, self.sc, [self.sheet], "")

    def test_unblinded_reader_cannot_be_saved_to_public_packet(self):
        target = self.packet / "public/result.html"
        with (
            patch.object(
                sys,
                "argv",
                [
                    "reader",
                    "--suite",
                    "合成",
                    str(self.packet),
                    str(self.sc),
                    "--out",
                    str(target),
                ],
            ),
            patch("sys.stderr"),
            self.assertRaises(SystemExit) as ctx,
        ):
            reader.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
