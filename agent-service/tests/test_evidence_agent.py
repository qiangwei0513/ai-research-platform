import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from research.evidence_agent import (
    MAX_QUOTE,
    EvidenceRecord,
    EvidenceSelection,
    build_evidence,
)


class EvidenceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.question = "请核对周二开放时段，并说明缺哪些数据。"
        self.sources = [
            {"id": 1, "title": "公告", "snippets": ["周二仅上午开放。没有周末记录。"]},
            {"id": 2, "title": "台账", "snippets": ["本周记录17人次。"]},
        ]

    async def invoke(self, selections, sources=None):
        mock = Mock()
        mock.final_output_as.return_value = EvidenceSelection.model_validate(selections)
        with patch(
            "research.evidence_agent.run_agent",
            new_callable=AsyncMock,
            return_value=mock,
        ) as call:
            value = await build_evidence(self.question, sources or self.sources)
        self.assertEqual(call.await_count, 1)
        agent, prompt = call.await_args.args
        self.assertEqual(agent.name, "Evidence Analyst")
        self.assertEqual(json.loads(prompt)["question"], self.question)
        self.assertEqual(call.await_args.kwargs["max_turns"], 1)
        return value

    async def test_short_snippets_keep_scopes_numbers_and_omitted_material(self):
        result = await self.invoke(
            {
                "facets": ["周二开放时段", "周二开放时段", "交通管理"],
                "records": [{"source_id": 1, "quote": "上午开放"}],
            }
        )
        self.assertEqual(result.facets, ["周二开放时段"])
        self.assertEqual(
            [r.quote for r in result.records],
            ["周二仅上午开放。没有周末记录。", "本周记录17人次。"],
        )
        self.assertEqual(result.rejected_records, 0)
        self.assertFalse(result.fallback)

    async def test_cross_source_fabrication_and_duplicates_filtered(self):
        result = await self.invoke(
            {
                "facets": ["缺哪些数据"],
                "records": [
                    {"source_id": 1, "quote": "本周记录17人次。"},
                    {"source_id": 2, "quote": "本周记录18人次。"},
                    {"source_id": 3, "quote": "没有周末记录。"},
                    {"source_id": 2, "quote": "本周记录17人次。"},
                    {"source_id": 2, "quote": "本周记录17人次。"},
                ],
            }
        )
        self.assertTrue(result.fallback)
        self.assertEqual(result.rejected_records, 3)
        self.assertEqual(len(result.records), 2)
        self.assertNotIn("18人", str(result.records))

    async def test_long_text_quotes_are_scoped_to_the_sentence_and_bounded(self):
        long = "历史说明。" * 90 + "未到场者不能视为反对。后续调查尚未开展。"
        unselected = "次年记录另行发布。" * 70
        result = await self.invoke(
            {
                "facets": ["缺哪些数据"],
                "records": [{"source_id": 1, "quote": "视为反对"}],
            },
            [{"id": 1, "snippets": [long, unselected]}],
        )
        self.assertTrue(result.fallback)
        self.assertEqual(result.records[0].quote, "未到场者不能视为反对。")
        self.assertIn(result.records[1].quote, unselected)
        self.assertTrue(all(len(r.quote) <= MAX_QUOTE for r in result.records))

    async def test_no_quotes_across_snippet_boundaries(self):
        result = await self.invoke(
            {"facets": [], "records": [{"source_id": 1, "quote": "个名额"}]},
            [{"id": 1, "snippets": ["只有一个", "名额登记完成"]}],
        )
        self.assertEqual(result.rejected_records, 1)
        self.assertTrue(result.fallback)
        self.assertTrue(all(f in self.question for f in result.facets))

    async def test_analyst_failure_uses_only_originals_and_cancellation_propagates(
        self,
    ):
        for error in (TimeoutError(), RuntimeError("provider unavailable")):
            with self.subTest(error=error):
                with patch("research.evidence_agent.run_agent", side_effect=error):
                    result = await build_evidence(self.question, self.sources)
                self.assertTrue(result.fallback)
                self.assertEqual(
                    result.records[1],
                    EvidenceRecord(source_id=2, quote="本周记录17人次。"),
                )
        with (
            patch(
                "research.evidence_agent.run_agent",
                side_effect=asyncio.CancelledError(),
            ),
            self.assertRaises(asyncio.CancelledError),
        ):
            await build_evidence(self.question, self.sources)

    async def test_duplicate_or_empty_sources_rejected_before_model(self):
        with patch("research.evidence_agent.run_agent", new_callable=AsyncMock) as call:
            for sources in ([], [self.sources[0], self.sources[0]]):
                with self.assertRaises(ValueError):
                    await build_evidence(self.question, sources)
            call.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
