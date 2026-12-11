"""Synthetic source-only tests for the opt-in interval conclusion."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from research.composition_check import math_errors
from research.grounded_calculator import verified_hints
from research.schemas import ReportSection
from research.verified_conclusion import verified_conclusion


def source(sid, text):
    return {
        "id": sid,
        "snippets": [text],
        "title": "核对记录",
        "url": f"https://example.test/{sid}",
    }


class VerifiedConclusionTests(unittest.TestCase):
    def setUp(self):
        self.union = "澄明园区东门和西门的通行卡去重后，最少和最多分别有多少张？"
        self.intersection = "澄明园区东门和西门的通行卡交集范围是多少？"
        self.docs = [
            source(7, "澄明园区东门通行卡去重后共46张。"),
            source(5, "其他地点曾采购300张通行卡。"),
            source(19, "澄明园区西门通行卡去重后共13张。"),
            source(21, "澄明园区已确认有7张通行卡在东门和西门都出现过。其余尚未比对。"),
        ]

    def test_only_three_relevant_sources_and_correct_union_arithmetic(self):
        result = verified_conclusion(self.union, self.docs)
        self.assertIsInstance(result, ReportSection)
        self.assertEqual(result.source_ids, [7, 19, 21])
        self.assertEqual(math_errors(result.text), [])
        for expected in (
            "同一口径",
            "最少46张",
            "最多52张",
            "交集下限",
            "46+13−13=46张",
            "46+13−7=52张",
            "无法确定唯一值",
            "完整的重合数",
        ):
            self.assertIn(expected, result.text)
        self.assertNotIn("300", result.text)
        self.assertNotIn("http", result.text)

    def test_intersection_uses_confirmed_minimum_and_smaller_count(self):
        result = verified_conclusion(self.intersection, self.docs)
        self.assertEqual(result.source_ids, [7, 19, 21])
        for expected in (
            "交集最少7张、最多13张",
            "已确认的重合数",
            "较小值",
            "无法确定唯一值",
        ):
            self.assertIn(expected, result.text)
        self.assertNotIn("合并总数", result.text)

    def test_equal_endpoints_are_a_point_value_for_both_operations(self):
        self.docs[-1] = source(21, "澄明园区已确认有13张通行卡在东门和西门都出现过。")
        for q, answer in ((self.union, "46张"), (self.intersection, "13张")):
            result = verified_conclusion(q, self.docs)
            self.assertIn("上下限均为" + answer, result.text)
            self.assertIn("交集下限为13张", result.text)
            self.assertNotIn("无法确定", result.text)
            self.assertNotIn("还需", result.text)
            self.assertEqual(math_errors(result.text), [])

    def test_one_original_document_can_ground_all_three_operands(self):
        docs = [
            source(
                28,
                "小组甲线会员按编号去重后共35人。小组乙线会员按编号去重后共15名。甲线和乙线至少有6位会员重合。",
            )
        ]
        result = verified_conclusion("小组甲线和乙线会员的并集上下限是多少？", docs)
        self.assertEqual(result.source_ids, [28])
        self.assertIn("最少35人、最多44人", result.text)

    def test_no_unrequested_quantity_or_ambiguous_operation(self):
        for question in (
            "各门的通行卡分别怎么去重？",
            "澄明园区东门和西门的通行卡去重后共有多少张？",
            "澄明园区东门和西门的通行卡去重后适用范围是什么？",
            "澄明园区东门和西门的通行卡并集和交集范围分别是多少？",
            "不要计算并集上下限，仅说明如何登记。",
        ):
            with self.subTest(question=question):
                self.assertIsNone(verified_conclusion(question, self.docs))
        self.assertIsNone(
            verified_conclusion(
                "合格率的取值范围是多少？", [source(1, "抽查共25台，其中合格20台。")]
            )
        )

    def test_missing_duplicate_conflicting_and_mismatched_proofs(self):
        for docs in (
            [],
            self.docs[:-1],
            self.docs + [source(7, "重复编号")],
            self.docs + [source(9, "澄明园区西门通行卡去重后共11张。")],
            self.docs[:-1]
            + [source(9, "澄明园区已确认有18张通行卡在东门和西门都出现过。")],
            self.docs[:-1]
            + [source(11, "另一个园区已确认有7张通行卡在东门和西门都出现过。")],
            self.docs[:-1]
            + [source(12, "澄明园区已确认有7名工作人员在东门和西门都出现过。")],
        ):
            with self.subTest(docs=docs):
                self.assertIsNone(verified_conclusion(self.union, docs))

    def test_does_not_render_stale_or_unattributed_receipts(self):
        by_id = {str(s["id"]): s["snippets"] for s in self.docs}
        (good,) = verified_hints(self.union, by_id)
        missing = deepcopy(good)
        missing["sources"].pop()
        wrong_id = deepcopy(good)
        wrong_id["sources"][0]["source_id"] = "5"
        ungrounded = deepcopy(good)
        ungrounded["sources"][2]["quote"] = "已确认有10张通行卡重合。"
        for hints in (
            [good, good],
            [missing],
            [wrong_id],
            [ungrounded],
            [dict(good, ok=False)],
            [dict(good, upper="99")],
            [dict(good, source_ids=["7", "19", "21", "5"])],
        ):
            with (
                self.subTest(hints=hints),
                patch(
                    "research.verified_conclusion.verified_hints", return_value=hints
                ),
            ):
                self.assertIsNone(verified_conclusion(self.union, self.docs))


if __name__ == "__main__":
    unittest.main()
