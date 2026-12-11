"""Post-generation repairs only, without model calls or benchmark inputs."""

import unittest
from unittest.mock import patch

from research.delivery_review import review_delivery
from research.schemas import ReportDraft, ReportSection
from research.team_evidence import Finding, Memo, evidence_passages


class DeliveryReviewTest(unittest.TestCase):
    def setUp(self):
        self.src = [
            {"id": 1, "snippets": ["拿手册。"]},
            {"id": 2, "snippets": ["领取时请带紫色预约条，电子版也可。"]},
        ]
        self.ps = evidence_passages(self.src)
        self.q = "请说明领取手册的地点和领取凭证。"
        self.memo = Memo(
            findings=[
                Finding(point="领取凭证", answer="请带紫色预约条。", evidence_ids=[2])
            ]
        )
        self.draft = ReportDraft(
            **{
                k: ReportSection(text="到二楼取手册。", source_ids=[1])
                for k in ReportDraft.model_fields
            }
        )

    def run_guard(self, other):
        return review_delivery(
            self.draft, self.q, self.src, self.ps, [self.memo, other]
        )

    def test_agreed_literal_only_preserves_original(self):
        result, receipt = self.run_guard(self.memo.model_copy(deep=True))
        self.assertEqual(receipt["added_passage_ids"], [2])
        self.assertIn(self.ps[1].quote, result.analysis.text)
        self.assertEqual(result.analysis.source_ids, [1, 2])
        self.assertEqual(self.draft.analysis.source_ids, [1])
        revised, audit = review_delivery(
            result, self.q, self.src, self.ps, [self.memo, self.memo]
        )
        self.assertEqual(audit["added_passage_ids"], [])
        self.assertEqual(result, revised)

    def test_no_cross_question_or_unverifiable_join(self):
        for f in [
            Finding(point="另一项", answer="带紫色预约条", evidence_ids=[2]),
            Finding(point="领取凭证", answer="带紫色预约条", evidence_ids=[1]),
            Finding(point="领取凭证", answer="带学生证。", evidence_ids=[2]),
            Finding(point="领取凭证", answer="带2张紫色预约条。", evidence_ids=[2]),
        ]:
            self.assertEqual(self.run_guard(Memo(findings=[f]))[0], self.draft)
        self.assertEqual(self.run_guard(Memo(available=False))[0], self.draft)
        with self.assertRaises(ValueError):
            review_delivery(
                self.draft,
                self.q,
                self.src,
                list(reversed(self.ps)),
                [self.memo, self.memo],
            )

    def test_bounded_calculation_replaces_conflicting_sentence_only(self):
        self.draft.conclusion.text = "总数范围为1至4件。请先确认调拨批次。"
        with patch(
            "research.delivery_review.verified_conclusion",
            return_value=ReportSection(text="合计4至8件。", source_ids=[2]),
        ):
            final, audit = self.run_guard(Memo())
        self.assertTrue(audit["verified_range"])
        self.assertEqual(final.conclusion.text, "合计4至8件。 请先确认调拨批次。")
        self.assertEqual(final.conclusion.source_ids, [2, 1])
