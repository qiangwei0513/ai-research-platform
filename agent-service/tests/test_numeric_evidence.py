import unittest

from research.numeric_evidence import numeric_hints


def source(s, sid=1, title=""):
    return {
        "id": sid,
        "title": title,
        "url": f"https://example.test/{sid}",
        "snippets": [s],
    }


class NumericEvidenceTests(unittest.TestCase):
    def test_arrival_margin_uses_matching_endpoint_and_source_id(self):
        docs = [
            source("周二17:32到中转站。", 3),
            source("周二17:38从中转站发车，17:55到北馆。", 8),
        ]
        hints = numeric_hints("周二17:15出发，需在18:00前抵达北馆，余量是多少？", docs)
        self.assertEqual(len(hints), 1)
        self.assertEqual(hints[0]["source_ids"], [8])
        self.assertIn("= 5 分钟", hints[0]["formula"])
        self.assertIn("17:55到北馆", hints[0]["evidence"])

    def test_no_wrong_site_day_or_rollover(self):
        q = "周二需在01:00前到北馆，余量是多少？"
        for s in (
            "周二23:55抵达北馆。",
            "周日00:55抵达北馆。",
            "00:55到北馆东门。",
            "次日00:55抵达北馆。",
            "周二00:55抵达北馆的班次已停运。",
        ):
            self.assertEqual(numeric_hints(q, [source(s)]), [])

    def test_end_time_rollover_with_duration(self):
        (hint,) = numeric_hints("演出几点结束？", [source("23:45开演，时长35分钟。")])
        self.assertIn("次日00:20", hint["formula"])
        self.assertEqual(
            numeric_hints("几点到达？", [source("18:00和19:00发车，单程25分钟。")]), []
        )

    def test_explicit_ratios_and_units(self):
        (hint,) = numeric_hints("甲组所占比例？", [source("共有80人，其中甲组60人。")])
        self.assertEqual(hint["formula"], "60人 ÷ 80人 × 100% = 75%")
        (rounded,) = numeric_hints("合格率多少？", [source("共3件，其中合格1件。")])
        self.assertIn("≈ 33.33%", rounded["formula"])
        for s in (
            "共有80份，其中社团60人。",
            "共0件，其中合格0件。",
            "共8人，其中报名10人。",
            "甲组30人，乙组50人。",
            "共100人，其中入馆30人次。",
        ):
            self.assertEqual(numeric_hints("占比是多少？", [source(s)]), [])

    def test_only_explicit_money_relations(self):
        cases = [
            ("每张22.50元，购买3张。", "67.5元"),
            ("票价30元，另收设备费5元。", "35元"),
            ("原价80元，现价72元。", "8元"),
        ]
        for s, expected in cases:
            (hint,) = numeric_hints("费用或者价差多少？", [source(s)])
            self.assertTrue(hint["formula"].endswith(expected))
        for s in (
            "甲30元，乙5元。",
            "每张22元，购买3册。",
            "价格至少30元，另收5元。",
            "原价20元，现价10元，另收5元。",
            "票价30元，另收5元/小时。",
        ):
            self.assertEqual(numeric_hints("费用是多少？", [source(s)]), [])

    def test_no_cross_source_combinations_or_unrelated_objective(self):
        self.assertEqual(
            numeric_hints(
                "比较两者费用。", [source("票价30元。"), source("另收5元。", 2)]
            ),
            [],
        )
        self.assertEqual(
            numeric_hints("活动的主办方是谁？", [source("票价30元，另收5元。")]), []
        )

    def test_dedup_limit(self):
        docs = [
            source("票价30元，另收5元。票价30元，另收5元。", i) for i in range(1, 10)
        ]
        hints = numeric_hints("询问费用。", docs)
        self.assertEqual(len(hints), 4)
        self.assertEqual([h["source_ids"] for h in hints], [[1], [2], [3], [4]])
