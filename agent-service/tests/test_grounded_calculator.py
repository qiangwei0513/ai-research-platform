"""Synthetic calculator cases. No model, datasets, network or credentials."""

import json
import unittest

from agents import AgentOutputSchema
from pydantic import BaseModel, ConfigDict
from research.grounded_calculator import CalculationRequest, calculate_grounded


def operand(sid, quote, value, unit, subject):
    return {
        "source_id": str(sid),
        "quote": quote,
        "value": str(value),
        "unit": unit,
        "subject": subject,
    }


def run(op, *terms, population=None, texts=None):
    docs = {}
    for x in (*terms, *((population,) if population else ())):
        docs.setdefault(x["source_id"], [])
        if x["quote"] not in docs[x["source_id"]]:
            docs[x["source_id"]].append(x["quote"])
    return calculate_grounded(
        {"op": op, "operands": list(terms), "population": population},
        texts if texts is not None else docs,
    )


class GroundedCalculatorTests(unittest.TestCase):
    def setUp(self):
        self.a = operand(1, "红组名单有18名成员", 18, "名", "红组")
        self.b = operand(2, "蓝组名单有12人", 12, "人", "蓝组")
        self.c = operand(3, "已确认重合5人", 5, "人", "重合")
        self.pop = operand(4, "全体成员共22人", 22, "人", "全体")
        self.price = operand(5, "票价为12.50元/张", "12.50", "元/张", "票价")
        self.qty = operand(6, "采购4张", 4, "张", "采购")

    def assertRejected(self, ret):
        self.assertIs(ret["ok"], False, ret)
        self.assertTrue(ret["error"])
        self.assertNotIn("value", ret)
        self.assertNotIn("lower", ret)

    def test_bounds_and_population(self):
        for op, low, high in (
            ("union_bounds", "18", "30"),
            ("intersection_bounds", "0", "12"),
        ):
            ret = run(op, self.a, self.b)
            self.assertTrue(ret["ok"], ret)
            self.assertEqual((ret["lower"], ret["upper"]), (low, high))
        ret = run("union_bounds", self.a, self.b, self.c)
        self.assertEqual((ret["lower"], ret["upper"]), ("18", "25"))
        self.assertIn("只作交集下限", ret["boundary"])
        ret = run("union_bounds", self.a, self.b, self.c, population=self.pop)
        self.assertEqual((ret["lower"], ret["upper"]), ("18", "22"))
        self.assertEqual(ret["source_ids"], ["1", "2", "3", "4"])
        self.assertEqual(ret["sources"][2]["quote"], self.c["quote"])
        ret = run("intersection_bounds", self.a, self.b, self.c, population=self.pop)
        self.assertEqual((ret["lower"], ret["upper"]), ("8", "12"))

    def test_exact_set_operations(self):
        c = operand(3, "两份名单的交集为8人", 8, "人", "交集")
        exact_union = run("union", self.a, self.b, c, population=self.pop)
        self.assertEqual(exact_union["value"], "22")
        u = operand(3, "两份名单去重后有22人", 22, "人", "去重")
        self.assertEqual(run("intersection", self.a, self.b, u)["exact"], "8")
        zero = operand(2, "蓝组名单有0人", 0, "人", "蓝组")
        ret = run("union_bounds", self.a, zero)
        self.assertEqual(ret["lower"], ret["upper"])

    def test_unconfirmed_and_incomplete_overlap_are_not_exact(self):
        for msg in ("至少重合5人", "已确认重合5人", "重合5人，另有若干待核实"):
            x = operand(3, msg, 5, "人", "重合")
            self.assertRejected(run("union", self.a, self.b, x))
            self.assertTrue(run("union_bounds", self.a, self.b, x)["ok"])
        for msg in (
            "疑似重合5人",
            "未确认重合5人",
            "最多重合5人",
            "红组共有5人",
            "尚未重合5人",
        ):
            x = operand(3, msg, 5, "人", "红组" if "红组" in msg else "重合")
            self.assertRejected(run("union_bounds", self.a, self.b, x))
        x = operand(3, "两表不少于5人重合", 5, "人", "重合")
        self.assertTrue(run("union_bounds", self.a, self.b, x)["ok"])

    def test_quantifier_clipped_out_of_quote(self):
        x = operand(3, "重合5人", 5, "人", "重合")
        docs = {
            "1": self.a["quote"],
            "2": self.b["quote"],
            "3": "复核时至少重合5人，另有若干待核实。",
        }
        self.assertRejected(run("union", self.a, self.b, x, texts=docs))
        ret = run("union_bounds", self.a, self.b, x, texts=docs)
        self.assertTrue(ret["ok"], ret)
        self.assertIn("至少", ret["sources"][2]["context"])

    def test_set_impossibilities_rejected(self):
        examples = [
            ("union_bounds", operand(3, "重合13名成员", 13, "名", "重合"), None),
            ("union", operand(3, "交集为5人", 5, "人", "交集"), self.pop),
            ("intersection", operand(3, "并集为17人", 17, "人", "并集"), None),
            ("intersection", operand(3, "并集为32人", 32, "人", "并集"), None),
            ("intersection", operand(3, "交集为10人", 10, "人", "交集"), None),
            ("union_bounds", None, operand(4, "全体成员共10人", 10, "人", "全体")),
            ("union_bounds", None, operand(4, "某组成员共20人", 20, "人", "某组")),
        ]
        for op, third, pop in examples:
            with self.subTest(op=op, third=third, pop=pop):
                self.assertRejected(
                    run(op, self.a, self.b, *([third] if third else []), population=pop)
                )

    def test_explicit_type_unit_and_object_mismatch(self):
        for x in (
            operand(2, "蓝组有12.5人", 12.5, "人", "蓝组"),
            operand(2, "蓝组有-4人", -4, "人", "蓝组"),
            operand(2, "蓝组累计12人次", 12, "人次", "蓝组"),
        ):
            self.assertRejected(run("union_bounds", self.a, x))
        for x, y in (
            ("原记录10个设备", "补充清单3个项目"),
            ("样本设备10个", "样本企业3个"),
        ):
            t = operand(1, x, 10, "个", "设备" if x.endswith("个") else "原记录")
            u = operand(2, y, 3, "个", "企业" if y.endswith("个") else "补充")
            self.assertRejected(run("union_bounds", t, u))
        self.assertRejected(run("add", self.qty, self.a))
        self.assertRejected(run("multiply", self.price, self.a))

    def test_ordinary_arithmetic_and_percent(self):
        self.assertEqual(run("add", self.a, self.b)["value"], "30")
        self.assertEqual(run("subtract", self.b, self.a)["value"], "-6")
        self.assertEqual(run("divide", self.a, self.b)["value"], "1.5")
        ret = run("percent", self.b, self.a)
        self.assertEqual(
            (ret["exact"], ret["value"], ret["rounded"]), ("200/3", "66.666667", True)
        )
        self.assertIn("≈", ret["formula"])
        self.assertRejected(run("percent", self.a, self.b))
        self.assertRejected(
            run("divide", self.a, operand(8, "昨日报名0人", 0, "人", "报名"))
        )
        self.assertEqual(run("multiply", self.qty, self.price)["unit"], "元")
        self.assertEqual(run("multiply", self.price, self.qty)["value"], "50")
        p = operand(1, "补助比例为12％", 12, "%", "补助比例")
        self.assertEqual(run("multiply", self.price, p)["value"], "1.5")
        ret = run("divide", operand(3, "实付15元", 15, "元", "实付"), self.qty)
        self.assertEqual((ret["value"], ret["unit"]), ("3.75", "元/张"))

    def test_number_binding_not_substrings_or_other_rows(self):
        t = operand(1, "红组有18人", 18, "人", "红组")
        for change in [
            {"value": "8"},
            {"value": "1"},
            {"subject": "蓝组"},
            {"quote": "红组有１８人"},
        ]:
            self.assertRejected(
                run(
                    "add",
                    {**t, **change},
                    self.b,
                    texts={"1": t["quote"], "2": self.b["quote"]},
                )
            )
        for original in ("红组有18人次", "红组有18人/天", "疑似红组有18人"):
            self.assertRejected(
                run("add", t, self.b, texts={"1": original, "2": self.b["quote"]})
            )
        for value, unit, quote in (
            (12, "人", "红组18人，蓝组12人"),
            (12, "人", "红组18人蓝组12人"),
            (3, "元", "红组-3元"),
            (2, "元", "红组12元"),
        ):
            self.assertRejected(
                run("add", operand(1, quote, value, unit, "红组"), self.b)
            )
        self.assertRejected(
            run("add", t, self.b, texts={"1": "缺少该引文", "2": self.b["quote"]})
        )
        self.assertRejected(
            run("add", t, self.b, texts={"1": ["红组有", "18人"], "2": self.b["quote"]})
        )
        self.assertRejected(
            run(
                "add",
                t,
                self.b,
                texts={"1": ["昨日红组有18人", "今日红组有18人"], "2": self.b["quote"]},
            )
        )
        self.assertRejected(run("add", self.a, self.a))

    def test_separate_numeric_roles_and_local_population(self):
        for quote, field, n in (
            ("交集8人另有5人", "另有", 5),
            ("另有5人并非重合", "另有", 5),
            ("两组共有15人", "两组", 15),
        ):
            self.assertRejected(
                run("union_bounds", self.a, self.b, operand(3, quote, n, "人", field))
            )
        pop = operand(4, "红组总人数为19人", 19, "人", "红组")
        self.assertRejected(run("union_bounds", self.a, self.b, population=pop))
        for quote, value in (
            ("红组8人至12人", 8),
            ("红组8人至12人", 12),
            ("红组在8–12人之间", 12),
            ("红组约为12人", 12),
        ):
            self.assertRejected(
                run("union_bounds", self.a, operand(4, quote, value, "人", "红组"))
            )

    def test_all_feasible_sets_lie_inside_reported_bounds(self):
        # For every feasible pair with given sizes in a four-element universe,
        # count actual union/intersection sizes, then compare attainable extrema.
        from itertools import combinations

        universe = set(range(4))
        choices = [set(s) for k in range(5) for s in combinations(universe, k)]
        pop = operand(4, "总体共有4人", 4, "人", "总体")
        for m, n, c in ((3, 2, 0), (3, 2, 2), (0, 3, 0), (2, 2, 1), (4, 4, 4)):
            a = operand(1, f"甲集合有{m}人", m, "人", "甲集合")
            b = operand(2, f"乙集合有{n}人", n, "人", "乙集合")
            floor = operand(3, f"至少重合{c}人", c, "人", "重合")
            pairs = [
                (x, y)
                for x in choices
                for y in choices
                if len(x) == m and len(y) == n and len(x & y) >= c
            ]
            for op, sizes in [
                ("union_bounds", [len(x | y) for x, y in pairs]),
                ("intersection_bounds", [len(x & y) for x, y in pairs]),
            ]:
                ret = run(op, a, b, floor, population=pop)
                self.assertEqual(
                    (int(ret["lower"]), int(ret["upper"])), (min(sizes), max(sizes))
                )

    def test_fullwidth_grouping_subspans_and_ledger(self):
        x = operand(1, "入库１，２００件", "1200", "件", "入库")
        y = operand(1, "出库67件", "67", "件", "出库")
        docs = {"1": ["无关段落", "周二入库１，２００件。今日出库67件。"]}
        ret = run("subtract", x, y, texts=docs)
        self.assertTrue(ret["ok"], ret)
        self.assertEqual((ret["value"], ret["source_ids"]), ("1133", ["1"]))
        self.assertEqual(
            (ret["sources"][0]["snippet_index"], ret["sources"][0]["offset"]), (1, 4)
        )
        self.assertEqual(json.loads(json.dumps(ret, ensure_ascii=False)), ret)

    def test_sdk_schema_and_malformed_plans(self):
        class Batch(BaseModel):
            model_config = ConfigDict(extra="forbid")
            requests: list[CalculationRequest]

        schema = AgentOutputSchema(Batch).json_schema()
        for obj in (
            schema,
            schema["$defs"]["CalculationRequest"],
            schema["$defs"]["Operand"],
        ):
            self.assertFalse(obj["additionalProperties"])
            self.assertCountEqual(obj["required"], obj["properties"])
        p = CalculationRequest(op="add", operands=[self.a, self.b], population=None)
        self.assertEqual(
            calculate_grounded(p, {"1": self.a["quote"], "2": self.b["quote"]})[
                "value"
            ],
            "30",
        )
        for plan in (
            None,
            {},
            {"op": "1+1", "operands": []},
            {"op": "add", "operands": [self.a, self.b], "injected": 1},
            {"op": "add", "operands": [{**self.a, "value": "10**1000"}, self.b]},
        ):
            self.assertRejected(calculate_grounded(plan, {}))
        self.assertRejected(run("add", self.a))
        self.assertRejected(run("subtract", self.a, self.b, population=self.pop))


class VerifiedHintsTests(unittest.TestCase):
    def setUp(self):
        self.question = "白塔园区东门和西门的票卡只计一次，最小和最大数量分别是多少？"
        self.sources = {
            "2": ["白塔园区东门票卡去重后共26张。"],
            "7": ["白塔园区西门票卡去重后共11张。"],
            "8": ["白塔园区已确认有3张票卡在东门和西门都出现过。其余尚未比对。"],
            "9": ["其他园区共印发125张票卡。"],
        }

    def hints(self, q=None, docs=None):
        from research.grounded_calculator import verified_hints

        return verified_hints(
            q or self.question, self.sources if docs is None else docs
        )

    def test_checked_cross_source_distinct_counts_and_floor(self):
        (ret,) = self.hints()
        self.assertEqual(
            (ret["op"], ret["lower"], ret["upper"]), ("union_bounds", "26", "34")
        )
        self.assertEqual(ret["source_ids"], ["2", "7", "8"])
        self.assertIn("max(0, c)", ret["formula"])
        self.assertIn("c=3张", ret["formula"])
        for proof in ret["sources"]:
            self.assertIn(
                proof["quote"], self.sources[proof["source_id"]][proof["snippet_index"]]
            )

    def test_single_document_and_intersection(self):
        docs = {
            "6": "杏园东线用户按账号去重后共30位。杏园西线用户按账号去重后共18人。东线和西线至少有7名用户重合。"
        }
        (ret,) = self.hints("杏园东线和西线用户的交集范围是多少？", docs)
        self.assertEqual(
            (ret["op"], ret["lower"], ret["upper"]), ("intersection_bounds", "7", "18")
        )

    def test_missing_ambiguous_and_mismatched_set_premises(self):
        cases = [
            {"8": []},
            {"2": ["白塔园区东门累计发放26张票卡，含重复入场票卡。"]},
            {"2": ["白塔园区东门票卡未去重共26张。"]},
            {"7": ["红石园区西门票卡去重后共11张。"]},
            {"8": ["白塔园区至少3张票卡在东门和南门都出现过。"]},
            {"8": ["白塔园区至少3名工作人员在东门和西门都出现过。"]},
            {"8": ["白塔园区疑似有3张票卡在东门和西门都出现过，其余尚未比对。"]},
            {"8": ["白塔园区已确认有13张票卡在东门和西门都出现过。"]},
            {"10": ["白塔园区西门票卡按编号去重后共17张。"]},
            {"8": ["白塔园区完整交集共有3张票卡，在东门和西门都出现过。"]},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                self.assertEqual(self.hints(docs=self.sources | changes), [])

    def test_only_explicit_question_with_matching_target(self):
        for q in (
            "谁签署了票卡清单？",
            "东门和西门的票卡如何去重？",
            "资料提到去重，请给出签字者姓名。",
            "无需计算并集范围，哪一页写了登记方法？",
            "红石园区东门和西门的票卡去重范围是多少？",
        ):
            self.assertEqual(self.hints(q), [])

    def test_explicit_subset_percent_and_counterexamples(self):
        q = "抽查设备中合格的占比是多少？"
        doc = "抽查设备共２５台，其中合格２０台。"
        (ret,) = self.hints(q, {"4": [doc]})
        self.assertEqual(
            (ret["op"], ret["value"], ret["unit"], ret["source_ids"]),
            ("percent", "80", "%", ["4"]),
        )
        for text in (
            "抽查设备共25台，其中合格26台。",
            "抽查设备共25台，其中合格20个。",
            "抽查设备共25台，其中退货20台。",
            "抽查设备共25台，另一天合格20台。",
            "抽查设备共25台，其中预计合格20台。",
            "学生参与考核共25人，其中合格20人。",
        ):
            self.assertEqual(self.hints(q, {"5": text}), [])
        self.assertEqual(
            self.hints(q, {"4": doc, "5": "抽查设备共30台，其中合格26台。"}), []
        )
        self.assertEqual(self.hints("何处可以取得抽查资料？", {"4": doc}), [])


if __name__ == "__main__":
    unittest.main()
