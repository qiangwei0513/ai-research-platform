"""Check paired aggregation and that the reviewed text matches the archive."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from . import replay_comparison as rc


class ReplayComparisonTest(unittest.TestCase):
    def test_means_use_equal_weight_per_question_and_preserve_ties(self):
        keys = {
            arm + cid: {"case_id": cid, "arm": arm}
            for arm in rc.ARMS
            for cid in ("X", "Y")
        }
        grades = {bid: [(0.5, None), (0.5, None)] for bid in keys}
        grades["multi_41X"] = [(1.0, 0.5), (0.5, 1.0)]
        with (
            patch.object(rc, "verify", return_value=(keys, {"X": [], "Y": []}, ["X"])),
            patch.object(rc, "read_ratings", return_value=grades),
        ):
            result = rc.score(Path("."))
        self.assertEqual(
            result["arms"]["multi_41"],
            {"coverage": 0.625, "support": 0.75, "support_denominator": 1},
        )
        self.assertEqual(
            result["multi_41_vs"]["single"],
            {"delta_pp": 12.5, "wins": 1, "ties": 1, "losses": 0},
        )

    def test_duplicate_id_rejected(self):
        def data(_):
            return iter([{"blind_id": "X"}, {"blind_id": "X"}])

        with (
            patch.object(rc, "lines", data),
            self.assertRaisesRegex(ValueError, "Duplicate key"),
        ):
            rc.indexed(Path("mock.jsonl"), "blind_id")

    def test_archived_ratings_and_reports_recompute(self):
        scores = rc.ROOT / "development-v41/comparison/scores.json"
        if not scores.exists():
            self.skipTest(
                "Run from the repository with the published supplemental archive"
            )
        self.assertEqual(rc.score(), json.loads(scores.read_text(encoding="utf8")))
        original = rc.indexed

        def tamper(path, field, arm=None):
            index = original(path, field, arm)
            if path.name == "reports.jsonl":
                next(iter(index.values()))["report"] += " altered"
            return index

        with (
            patch.object(rc, "indexed", tamper),
            self.assertRaisesRegex(ValueError, "Report mismatch"),
        ):
            rc.verify(rc.ROOT)
