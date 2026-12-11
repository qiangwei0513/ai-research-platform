import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from agents.agent_output import AgentOutputSchema
from agents.exceptions import MaxTurnsExceeded, ModelBehaviorError
from openai import OpenAIError
from research import structured_recovery as recovery
from research.schemas import (
    ReportDraft,
    ReportSection,
    SearchBundle,
    SearchItem,
    SearchPlan,
    SearchSource,
    validate_search_plan,
)
from research.searcher import execute_search_plan
from research.writer_agent import prepare_sources, render_report


def valid_plan():
    return SearchPlan(
        goal="查阅修订记录",
        searches=[
            SearchItem(query=q, reason="核对原始记录") for q in ("草案", "正式版")
        ],
    )


def bundle():
    return SearchBundle(
        goal="核对指南",
        status="completed",
        sources=[
            SearchSource(
                url="https://example.org/1",
                title="指南",
                snippets=[
                    "通勤时间以冬季记录为准。",
                    "有疑问请访问 https://example.org/faq",
                ],
                queries=[],
            ),
            SearchSource(
                url="https://example.org/2",
                title="夏季",
                snippets=["夏季样本不含周末。"],
                queries=[],
            ),
        ],
        tasks=[],
    )


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid_plan_passes_unchanged_and_runs_once(self):
        p = valid_plan()
        with patch.object(
            recovery.planner_agent, "create_plan", AsyncMock(return_value=p)
        ) as make:
            self.assertIs(await recovery.create_robust_plan("  核对指南  "), p)
        make.assert_awaited_once_with("核对指南")

    async def test_validator_failures_return_distinct_deterministic_question_queries(
        self,
    ):
        question = "《通勤指南》本期用哪个版本，周末是否适用？\n回答格式：请分两段。"
        invalid = valid_plan()
        for attr, value in [
            ("goal", ""),
            ("searches", []),
            (
                "searches",
                [
                    SearchItem(query=" ", reason="核对原始记录"),
                    valid_plan().searches[1],
                ],
            ),
            ("searches", valid_plan().searches[0:1] * 2),
        ]:
            with self.subTest(attr=attr, value=value):
                candidate = invalid.model_copy(update={attr: value})
                try:
                    validate_search_plan(candidate)
                except ValueError as err:
                    error = err
                with patch.object(
                    recovery.planner_agent, "create_plan", AsyncMock(side_effect=error)
                ):
                    actual = await recovery.create_robust_plan(question)
                    self.assertEqual(
                        actual, await recovery.create_robust_plan(question)
                    )
                self.assertEqual(len(actual.searches), 2)
                self.assertNotEqual(actual.searches[0].query, actual.searches[1].query)
                self.assertIn("版本", actual.searches[0].query)
                self.assertIn("通勤指南", actual.searches[1].query)
                self.assertIn("周末", actual.searches[1].query)
                self.assertNotIn("回答格式", actual.model_dump_json())
                validate_search_plan(actual)

    async def test_recovered_or_reviewed_query_is_the_query_actually_searched(self):
        with patch.object(
            recovery.planner_agent,
            "create_plan",
            AsyncMock(side_effect=ValueError("搜索计划包含重复的搜索词")),
        ):
            proposal = await recovery.create_robust_plan(
                "哪一版手册生效，附录何时修订？"
            )
        for reviewed in (False, True):
            approved = proposal.model_copy(deep=True)
            if reviewed:
                approved.searches[-1].query = "人工指定的附录修订公告"
            expected = [s.query for s in approved.searches]

            async def frozen(query):
                return {"query": query, "results": [], "cache_status": "frozen"}

            with patch(
                "research.search_agent.fetch_web_results", AsyncMock(side_effect=frozen)
            ) as search:
                result = await execute_search_plan(approved)
            self.assertEqual(
                [call.args[0] for call in search.await_args_list], expected
            )
            self.assertEqual(
                [task.executed_queries for task in result.tasks],
                [[q] for q in expected],
            )

    async def test_valid_opaque_single_topic_and_long_input(self):
        invalid_type = TypeError("Final output is not of type SearchPlan")
        with patch.object(
            recovery.planner_agent, "create_plan", AsyncMock(side_effect=invalid_type)
        ):
            for q in [
                "风能",
                "Q",
                "数" * 5000,
                "a" * 100 + "，" + "b" * 600 + "，丙。丁",
            ]:
                p = await recovery.create_robust_plan(q)
                self.assertGreaterEqual(len(p.searches), 2)
                validate_search_plan(p)

    async def test_real_sdk_schema_failure_recovers_without_model(self):
        with self.assertRaises(ModelBehaviorError) as ctx:
            AgentOutputSchema(SearchPlan).validate_json('{"searches":"wrong"}')
        with patch.object(
            recovery.planner_agent, "create_plan", AsyncMock(side_effect=ctx.exception)
        ):
            p = await recovery.create_robust_plan("how is renewable capacity measured?")
            self.assertIn("renewable", p.searches[0].query)
            self.assertNotEqual(p.searches[0].reason, p.searches[1].reason)

    async def test_operational_errors_are_not_converted(self):
        for exc in [
            asyncio.CancelledError(),
            TimeoutError(),
            RuntimeError("Shared model turn budget exhausted"),
            MaxTurnsExceeded("cap"),
            OpenAIError("provider unavailable"),
            ValueError("configuration"),
            ModelBehaviorError("unexpected tool call"),
            TypeError("unexpected type from transport"),
        ]:
            with self.subTest(cls=type(exc).__name__):
                with (
                    patch.object(
                        recovery.planner_agent,
                        "create_plan",
                        AsyncMock(side_effect=exc),
                    ),
                    self.assertRaises(type(exc)) as ctx,
                ):
                    await recovery.create_robust_plan("指南")
                self.assertIs(ctx.exception, exc)
                with (
                    patch.object(
                        recovery.writer_agent,
                        "draft_report",
                        AsyncMock(side_effect=exc),
                    ),
                    self.assertRaises(type(exc)) as ctx,
                ):
                    await recovery.create_robust_draft("指南", valid_plan(), bundle())
                self.assertIs(ctx.exception, exc)

    async def test_invalid_input_and_missing_material_fail_before_models(self):
        for question in (" ", "超" * 5001):
            with patch.object(
                recovery.planner_agent, "create_plan", AsyncMock()
            ) as model:
                with self.assertRaises(ValueError):
                    await recovery.create_robust_plan(question)
                model.assert_not_awaited()
        empty = bundle().model_copy(update={"sources": []})
        with patch.object(recovery.writer_agent, "draft_report", AsyncMock()) as model:
            with self.assertRaises(ValueError):
                await recovery.create_robust_draft("指南", valid_plan(), empty)
            model.assert_not_awaited()

    def test_repair_does_not_rebind_mixed_or_fabricated_citations(self):
        good = ReportSection(text="通勤时间以冬季记录为准。", source_ids=[1])
        section = ReportSection(text="这一季整年有效。", source_ids=[2, 999])
        bad = ReportDraft(
            conclusion=section,
            analysis=good,
            applicability=ReportSection(
                text="正文含网址 www.example.org", source_ids=[1]
            ),
            limitations=ReportSection(text="适用范围不明。", source_ids=[]),
        )
        data = bundle()
        sources = prepare_sources(data)
        fixed = recovery.repair_draft_structure(
            bad, sources, question="夏季样本有哪些限制？"
        )
        self.assertNotIn("整年有效", fixed.conclusion.text)
        self.assertIn(sources[1]["snippets"][0], fixed.conclusion.text)
        self.assertEqual(fixed.conclusion.source_ids, [2])
        self.assertEqual(fixed.analysis, good)
        self.assertEqual(fixed.limitations, bad.limitations)
        self.assertNotIn("www.", fixed.applicability.text)
        self.assertEqual(bad.conclusion.source_ids, [2, 999])
        render_report(fixed, sources, data)

    async def test_malformed_first_draft_uses_attributable_records_once(self):
        question, p, data = "通勤时间如何确定？", valid_plan(), bundle()
        error = ModelBehaviorError("Invalid JSON when parsing model output")
        with patch.object(
            recovery.writer_agent, "draft_report", AsyncMock(side_effect=error)
        ) as model:
            fixed = await recovery.create_robust_draft(question, p, data, reviewed=True)
        model.assert_awaited_once_with(
            question, p, data, reviewed=True, independent_review=True
        )
        sources = prepare_sources(data)
        self.assertIn(sources[0]["snippets"][0], fixed.conclusion.text)
        self.assertEqual(fixed.conclusion.source_ids, [1])
        self.assertIn(sources[1]["snippets"][0], fixed.analysis.text)
        self.assertEqual(fixed.analysis.source_ids, [2])
        self.assertFalse(fixed.applicability.source_ids)
        self.assertFalse(fixed.limitations.source_ids)
        render_report(fixed, sources, data)

    def test_empty_long_and_url_only_text_still_render_without_invented_facts(self):
        data = bundle()
        data.sources = data.sources[:1]
        data.sources[0].snippets = ["https://example.org/faq"]
        sources = prepare_sources(data)
        invalid = ReportDraft(
            **{
                n: ReportSection(text=t, source_ids=[])
                for n, t in zip(
                    ReportDraft.model_fields, ["", "超" * 1600, "x", "https://foo.bar"]
                )
            }
        )
        fixed = recovery.repair_draft_structure(invalid, sources)
        self.assertIn("未形成独立判断", fixed.conclusion.text)
        self.assertEqual(fixed.conclusion.source_ids, [1])
        render_report(fixed, sources, data)


if __name__ == "__main__":
    unittest.main()
