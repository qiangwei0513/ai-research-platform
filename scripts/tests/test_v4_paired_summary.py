"""Synthetic four-arm scores only. No real holdout content or reviews are needed."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from statistics import fmean

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import v4_paired_summary as report


def synthetic(
    new=(1.0, 0.2, 0.5, 0),
    original=(0.5, 0.2, 0.7, 0),
    strong=(0.4, 0, 0.3, 0),
    legacy=None,
    repeats=1,
    completion=None,
    unknown=(),
):
    cover = dict(
        zip(report.ARMS, [new, original, strong, new if legacy is None else legacy])
    )
    ids = [f"S{i}" for i in range(len(new))]
    categories = {cid: "综合" if i < 3 else "计算" for i, cid in enumerate(ids)}
    rows = [
        {
            "case_id": cid,
            **{
                a: {
                    "coverage_all": cover[a][i],
                    "completion": (completion or {}).get((i, a), 1),
                    "tokens": None if (i, a) in unknown else 0,
                }
                for a in report.ARMS
            },
        }
        for i, cid in enumerate(ids)
    ]
    arms, den = {}, {}
    for a in report.ARMS:
        comp = sum(round(r[a]["completion"] * repeats) for r in rows)
        known = sum(r[a]["tokens"] is not None for r in rows)
        arms[a] = {
            k: fmean(r[a][k] for r in rows) for k in ("completion", "coverage_all")
        }
        den[a] = {
            "attempts": len(rows) * repeats,
            "cases_for_coverage": len(rows),
            "completed": comp,
            "attempts_with_complete_tokens": known * repeats,
            "cases_with_complete_tokens": known,
        }
    return {
        "conditions": {"cases": ids, "repeats": repeats},
        "case_count": len(rows),
        "attempts": len(rows) * repeats * 4,
        "rater_count": 2,
        "per_case": rows,
        "arms": arms,
        "denominators": den,
        "complete_token_attempts": sum(
            v["attempts_with_complete_tokens"] for v in den.values()
        ),
    }, categories


class PairedTests(unittest.TestCase):
    def test_differences_failures_token_unknown_and_zero(self):
        scores, cats = synthetic(
            completion={(3, report.NEW): 0}, unknown={(3, report.NEW)}
        )
        out = report.compare(scores, cats, resamples=100)
        pair = out["comparisons"]["single"]
        self.assertAlmostEqual(pair["mean_delta_pp"], 7.5)
        self.assertEqual((pair["wins"], pair["ties"], pair["losses"]), (1, 2, 1))
        self.assertEqual(
            (
                pair["new_completed"],
                pair["control_completed"],
                pair["attempts_per_arm"],
            ),
            (3, 4, 4),
        )
        self.assertEqual(out["arms"][report.NEW]["attempts_with_unknown_tokens"], 1)
        self.assertEqual(out["arms"]["single"]["attempts_with_complete_tokens"], 4)
        self.assertAlmostEqual(
            out["by_category"]["综合"]["mean_delta_pp"]["single"], 10
        )
        self.assertEqual(out["by_category"]["计算"]["case_count"], 1)
        self.assertEqual(
            out["comparisons"]["legacy_multi"]["descriptive_95_interval_pp"], [0, 0]
        )
        self.assertEqual(out["comparisons"]["legacy_multi"]["ties"], 4)
        self.assertFalse(out["gate"]["passed"])

    def test_exact_threshold_both_controls_and_completion_required(self):
        for strong, delivery, passed in [
            (0.7, 1, True),
            (0.70000001, 1, False),
            (0.7, 0.5, False),
        ]:
            with self.subTest(strong=strong, delivery=delivery):
                # Two cases keep the mean at +10 pp even with a failed repeat on S1.
                kw = {
                    "new": (1, 0.4),
                    "original": (0.9, 0.3),
                    "strong": (strong + 0.2, 0.3),
                    "legacy": (1, 1),
                    "repeats": 2,
                    "completion": {(1, report.NEW): delivery},
                }
                scores, cats = synthetic(**kw)
                out = report.compare(scores, cats, resamples=50)
                self.assertEqual(out["gate"]["passed"], passed)
                self.assertTrue(out["gate"]["by_control"]["single"]["coverage_met"])
                self.assertEqual(
                    out["gate"]["by_control"]["single"]["completion_met"], delivery == 1
                )

    def test_partial_token_reporting_with_repeats(self):
        scores, cats = synthetic(repeats=2, unknown={(0, "single"), (1, "single")})
        # One of two repeats known on S2, both known on S3.
        scores["denominators"]["single"]["attempts_with_complete_tokens"] -= 1
        scores["complete_token_attempts"] -= 1
        v = report.compare(scores, cats, resamples=5)["arms"]["single"]
        self.assertEqual(
            (v["cases_with_complete_tokens"], v["attempts_with_unknown_tokens"]), (2, 5)
        )

    def test_stratified_bootstrap_keeps_category_weights_and_is_order_invariant(self):
        scores, cats = synthetic(new=(1, 1, 1, 0), original=(0, 0, 0, 1))
        out = report.compare(scores, cats, seed=15, resamples=100)
        self.assertEqual(
            out["comparisons"]["single"]["descriptive_95_interval_pp"], [50, 50]
        )
        scores["per_case"].reverse()
        self.assertEqual(out, report.compare(scores, cats, seed=15, resamples=100))
        self.assertEqual(
            (out["interval"]["seed"], out["interval"]["resamples"]), (15, 100)
        )

    def test_invalid_denominators_and_unscored_data_are_rejected(self):
        scores, cats = synthetic()
        changes = [
            (("denominators", "single", "cases_for_coverage"), 3),
            (("denominators", "single", "attempts"), 5),
            (("denominators", "single", "completed"), 3),
            (("denominators", "single", "attempts_with_complete_tokens"), 3),
            (("denominators", "single", "cases_with_complete_tokens"), 3),
            (("complete_token_attempts",), 14),
            (("attempts",), 15),
            (("per_case", 0, report.NEW, "completion"), 0),
            (("per_case", 1, report.NEW, "completion"), 0.5),
            (("per_case", 0, report.NEW, "coverage_all"), float("nan")),
            (("per_case", 0, "case_id"), "S1"),
            (("arms", "single", "coverage_all"), 0.1),
            (("rater_count",), 0),
        ]
        for path, value in changes:
            with self.subTest(path=path):
                copy = deepcopy(scores)
                target = copy
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                with self.assertRaises(ValueError):
                    report.compare(copy, cats, resamples=2)
        with self.assertRaises(ValueError):
            report.compare(scores, {**cats, "extra": "计算"}, resamples=2)

    def test_cli_outputs_validate_input_hash_and_omit_question(self):
        scores, cats = synthetic()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sp, cp, out = root / "scores.json", root / "cases.jsonl", root / "output"
            cp.write_text(
                "".join(
                    json.dumps(
                        {"id": k, "category": v, "question": "NEVER_INCLUDE_QUESTION"}
                    )
                    + "\n"
                    for k, v in cats.items()
                ),
                encoding="utf-8",
            )
            scores["conditions"]["cases_sha256"] = hashlib.sha256(
                cp.read_bytes()
            ).hexdigest()
            sp.write_text(json.dumps(scores), encoding="utf-8")
            cmd = [
                sys.executable,
                str(SCRIPTS / "v4_paired_summary.py"),
                "--scores",
                str(sp),
                "--cases",
                str(cp),
                "--out-dir",
                str(out),
                "--seed",
                "42",
                "--resamples",
                "25",
            ]
            subprocess.run(cmd, capture_output=True, check=True)
            raw = (out / "paired-summary.json").read_text(encoding="utf-8")
            md = (out / "paired-summary.md").read_text(encoding="utf-8")
            self.assertNotIn("NEVER_INCLUDE", raw + md)
            data = json.loads(raw)
            self.assertEqual(
                data["inputs"]["scores_sha256"],
                hashlib.sha256(sp.read_bytes()).hexdigest(),
            )
            self.assertIn("+7.50", md)
            self.assertIn("未达到预设门槛", md)
            cp.write_bytes(cp.read_bytes() + b"\n")
            failed = subprocess.run(cmd, check=False, capture_output=True, text=True)
            self.assertEqual(failed.returncode, 2)
            self.assertIn("SHA-256", failed.stderr)


if __name__ == "__main__":
    unittest.main()
