import unittest
from unittest.mock import AsyncMock, patch

from research.schemas import (
    ReportDraft,
    ReportSection,
    SearchPlan,
    SearchBundle,
    SearchSource,
)
from research.writer_agent import draft_checks, draft_report


class DraftChecksTest(unittest.IsolatedAsyncioTestCase):
    def draft(self, text, ids):
        section = ReportSection(text=text, source_ids=ids)
        return ReportDraft(
            conclusion=section,
            analysis=section,
            applicability=section,
            limitations=section,
        )

    def test_numbers_must_be_in_cited_material_or_checked_formula(self):
        docs = [
            {"id": 1, "excerpts": ["截至16:00，15:55抵达。"]},
            {"id": 2, "excerpts": ["估算9分钟。"]},
        ]
        ok = self.draft("余量5分钟。", [1])
        hint = [{"source_ids": [1], "formula": "16:00 − 15:55 = 5 分钟"}]
        self.assertEqual(draft_checks(ok, "余量？", docs, hint), ([], []))
        self.assertTrue(
            draft_checks(self.draft("余量9分钟。", [1]), "余量？", docs, hint)[1]
        )
        self.assertTrue(
            draft_checks(self.draft("具体结论。", []), "余量？", docs, hint)[0]
        )

    async def test_failed_optional_revision_preserves_first_draft(self):
        d = self.draft("资料中的计数为13次。", [1])

        class Result:
            def final_output_as(self, *a, **kw):
                return d

        bundle = SearchBundle(
            goal="项目",
            status="completed",
            tasks=[],
            sources=[
                SearchSource(
                    title="资料",
                    url="https://example.org/a",
                    snippets=["实测3次。"],
                    queries=[],
                )
            ],
        )
        with patch(
            "research.writer_agent.run_agent",
            AsyncMock(side_effect=[Result(), TimeoutError()]),
        ) as model:
            out = await draft_report(
                "记录是几次？", SearchPlan(goal="项目", searches=[]), bundle
            )
        self.assertEqual(out, d)
        self.assertEqual(model.await_count, 2)
