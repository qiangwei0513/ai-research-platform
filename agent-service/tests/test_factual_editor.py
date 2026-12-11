import asyncio
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from research.factual_editor import (
    arithmetic,
    accepted_edit,
    apply_edits,
    inspect_draft,
)
from research.review_types import ReviewReceipt, SectionEdit
from research.evidence_types import EvidenceRecord
from research.schemas import ReportDraft, ReportSection


class EditorTest(unittest.IsolatedAsyncioTestCase):
    sources = [
        {"id": 1, "title": "盘点", "snippets": ["本次共有27件。"]},
        {"id": 2, "title": "容量", "snippets": ["每箱最多10件。"]},
    ]
    question = "需几箱？"

    def edit(self):
        return SectionEdit(
            section="analysis",
            replacement="27件，每箱10件，因此至少3箱。",
            expression="ceil(27/10)",
            proofs=[
                EvidenceRecord(source_id=1, quote="共有27件"),
                EvidenceRecord(source_id=2, quote="每箱最多10件"),
            ],
        )

    def test_expression_is_bounded_and_recomputes_cited_inputs(self):
        self.assertEqual(arithmetic("ceil(27/10)", "27件,10件"), Decimal(3))
        self.assertEqual(arithmetic("(12-3)*2", "12张每张2元，3张免票"), Decimal(18))
        for expr in (
            "27/0",
            '__import__("os")',
            "27**10",
            "27+11",
            "ceil(27,10)",
            "0x10",
            "27e10",
            "()",
        ):
            self.assertIsNone(arithmetic(expr, "27件,10件,0件"), expr)

    def test_preserve_original_on_unverified_new_number_or_wrong_source(self):
        e = self.edit()
        self.assertTrue(accepted_edit(e, self.question, self.sources, []))
        self.assertFalse(
            accepted_edit(
                e.model_copy(update={"replacement": "至少4箱"}),
                self.question,
                self.sources,
                [],
            )
        )
        self.assertFalse(
            accepted_edit(
                e.model_copy(update={"expression": "ceil(27/9)"}),
                self.question,
                self.sources,
                [],
            )
        )
        self.assertFalse(
            accepted_edit(
                e.model_copy(
                    update={"proofs": [EvidenceRecord(source_id=2, quote="共有27件")]}
                ),
                self.question,
                self.sources,
                [],
            )
        )
        sec = ReportSection(text="待核示例", source_ids=[1])
        initial = ReportDraft(
            **{
                k: sec
                for k in ("conclusion", "analysis", "applicability", "limitations")
            }
        )
        final = apply_edits(initial, ReviewReceipt(status="reviewed", edits=[e]))
        self.assertEqual(final.analysis.source_ids, [1, 2])
        self.assertEqual(final.conclusion, initial.conclusion)
        self.assertNotEqual(final.analysis, initial.analysis)

    async def test_editor_failure_and_cancellation(self):
        sec = ReportSection(text="原稿", source_ids=[1])
        first = ReportDraft(
            **{
                k: sec
                for k in ("conclusion", "analysis", "applicability", "limitations")
            }
        )
        with patch(
            "research.factual_editor.run_agent", AsyncMock(side_effect=TimeoutError())
        ):
            out = await inspect_draft(self.question, self.sources, first)
            self.assertEqual(out.status, "unavailable")
            self.assertEqual(apply_edits(first, out), first)
        with patch(
            "research.factual_editor.run_agent",
            AsyncMock(side_effect=asyncio.CancelledError()),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await inspect_draft(self.question, self.sources, first)
