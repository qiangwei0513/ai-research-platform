import unittest
from unittest.mock import AsyncMock, patch

from research.claim_team import (
    AnswerSection,
    AnswerText,
    Notes,
    clean_notes,
    finish_composition,
)
from research.composition_check import check_answer, math_errors
from research.schemas import SearchItem, SearchPlan, SearchSource, SearchTaskResult
from research.team_evidence import Finding, Memo, evidence_passages
from research.workflow import resume_research_workflow, run_research_workflow


def four(ids):
    return AnswerText(
        **{
            k: AnswerSection(text="当前规定仅适用本季。", evidence_ids=ids)
            for k in AnswerText.model_fields
        }
    )


class TeamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.src = [
            {
                "id": 1,
                "title": "现行",
                "snippets": ["现行只用甲方案。第二项尚未确认。"],
                "url": "https://example.org/a",
            },
            {
                "id": 2,
                "title": "旧案",
                "snippets": ["草案使用乙方案。已撤回。"],
                "url": "https://example.org/b",
            },
        ]
        self.units = evidence_passages(self.src)
        self.primary = Memo(
            findings=[
                Finding(point="本季方案", answer="本季使用甲方案。", evidence_ids=[1])
            ]
        )

    def test_stable_ids_and_rejection(self):
        self.assertEqual([p.source_id for p in self.units], [1, 2, 1, 2])
        for p in self.units:
            self.assertTrue(
                any(p.quote in s for s in self.src[p.source_id - 1]["snippets"])
            )
        notes = Notes(
            findings=self.primary.findings
            + [
                Finding(point="x", answer="另有资料。", evidence_ids=[99]),
                Finding(point="x", answer="7+5=14件。", evidence_ids=[2]),
            ]
        )
        memo = clean_notes(notes, self.units, self.src)
        self.assertEqual(memo.findings, self.primary.findings)
        self.assertEqual(memo.rejected, 2)

    def test_arithmetic_alert_is_not_a_semantic_judgment(self):
        self.assertTrue(math_errors("8×5−2=39"))
        self.assertTrue(math_errors("40分钟，未超过38分钟"))
        self.assertFalse(math_errors("8×5−2=38"))
        self.assertFalse(math_errors("本月40件，上月38件"))

    def test_source_checked_range_requests_review_only_if_omitted(self):
        receipt = {
            "op": "union_bounds",
            "lower": "3",
            "upper": "8",
            "unit": "种",
            "formula": "区间 [3,8]",
            "boundary": "同一对象",
        }
        draft = four([1])
        self.assertEqual(check_answer(draft, self.units, [], [receipt])[0][0], "math")
        for wording in ("至少3种、最多8种。", "3种至8种。"):
            draft.conclusion.text = wording
            self.assertEqual(check_answer(draft, self.units, [], [receipt]), [])

    async def test_mixed_invalid_ids_are_not_silently_reassigned(self):
        invalid = four([1, 99])
        with self.assertRaises(ValueError):
            await finish_composition(
                AsyncMock(return_value=invalid), "本季？", self.src, self.units, []
            )
        draft, _audit = await finish_composition(
            AsyncMock(return_value=invalid),
            "本季？",
            self.src,
            self.units,
            [self.primary],
        )
        self.assertEqual(draft.conclusion.text, self.primary.findings[0].answer)
        self.assertEqual(draft.limitations.source_ids, [])

    async def test_retry_repairs_invalid_refs_and_keeps_valid_first_when_tied(self):
        bad = four([99])
        good = four([1])
        runner = AsyncMock(side_effect=[bad, good])
        draft, audit = await finish_composition(
            runner, "本季？", self.src, self.units, [self.primary]
        )
        self.assertEqual(draft.conclusion.source_ids, [1])
        self.assertEqual(audit.selected, "revision")
        self.assertTrue(audit.retried)
        runner = AsyncMock(side_effect=[bad, bad])
        draft, audit = await finish_composition(
            runner, "本季？", self.src, self.units, [self.primary]
        )
        self.assertEqual(draft.conclusion.text, "本季使用甲方案。")
        self.assertIn("conclusion", audit.repaired_sections)
        with self.assertRaises(ValueError):
            await finish_composition(
                AsyncMock(side_effect=[bad, bad]), "本季？", self.src, self.units, []
            )

    async def test_no_retry_for_valid_report(self):
        runner = AsyncMock(return_value=four([1]))
        _draft, audit = await finish_composition(
            runner, "本季？", self.src, self.units, [self.primary]
        )
        self.assertFalse(audit.retried)
        runner.assert_awaited_once()

    async def test_public_workflow_and_human_resume_have_independent_parents(self):
        plan = SearchPlan(
            goal="核对条款",
            searches=[
                SearchItem(query="本季安排", reason="本季"),
                SearchItem(query="原始条款", reason="范围"),
            ],
        )

        async def search(item):
            src = SearchSource(
                title="说明",
                url="https://example.org/a",
                snippets=["现行只用甲方案。"],
                queries=[item.query],
            )
            return SearchTaskResult(
                query=item.query,
                reason=item.reason,
                status="success",
                source_urls=[src.url],
            ), [src]

        async def generate(*args, **kwargs):
            return await finish_composition(
                AsyncMock(return_value=four([1])), args[0], args[1], args[2], args[3]
            )

        for approved in (False, True):
            with (
                patch.dict("os.environ", {"RESEARCH_FLOW_PROFILE": "v4"}),
                patch(
                    "research.structured_recovery.create_robust_plan",
                    AsyncMock(return_value=plan),
                ) as planner,
                patch("research.searcher.run_search_task", side_effect=search),
                patch(
                    "research.claim_team.make_memo",
                    AsyncMock(return_value=self.primary),
                ) as agents,
                patch("research.claim_team.compose", side_effect=generate) as writer,
            ):
                result = (
                    await resume_research_workflow("本季方案？", plan)
                    if approved
                    else await run_research_workflow("本季方案？", profile="v4")
                )
            self.assertEqual(planner.await_count, 0 if approved else 1)
            self.assertEqual(agents.await_count, 2)
            self.assertTrue(agents.await_args.kwargs["counter"])
            self.assertTrue(all(h.version == "4.0" for h in result.messages))
            graph = {h.kind: h for h in result.messages}
            self.assertEqual(
                graph["checks.prepared"].parents, (graph["sources.shared"].message_id,)
            )
            self.assertEqual(
                graph["answers.prepared"].parents,
                (graph["evidence.collected"].message_id,),
            )
            self.assertEqual(
                set(graph["team.composed"].parents),
                {
                    graph["checks.prepared"].message_id,
                    graph["answers.prepared"].message_id,
                },
            )
            self.assertEqual(
                result.search.team_evidence.passages[0].quote, "现行只用甲方案。"
            )
            self.assertEqual(writer.call_args.args[-1], plan if approved else None)
            self.assertIn("https://example.org/a", result.result)
