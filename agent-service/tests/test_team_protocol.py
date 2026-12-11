"""V4 must validate both independent branches, not merely record model output."""

import unittest

from research.protocol import BranchResult, Handoffs, WritingInput
from research.schemas import (
    ReportDraft,
    ReportSection,
    SearchItem,
    SearchPlan,
    SearchSource,
    SearchTaskResult,
)
from research.source_merge import merge_branches
from research.team_evidence import Finding, Memo


class TeamProtocolTest(unittest.TestCase):
    def setUp(self):
        self.bus = Handoffs("review", version="4.0")
        plan = SearchPlan(
            goal="核对安排",
            searches=[SearchItem(query=w, reason="查通告") for w in ("交通", "班次")],
        )
        root = self.deliver("plan.created", "planner", "coordinator", plan)
        parents, branches = [], []
        for idx, item in enumerate(plan.searches):
            assignment = self.deliver(
                "search.assigned", "coordinator", "search", item, root
            )
            src = SearchSource(
                title=item.query,
                url=f"https://example.org/{idx}",
                snippets=["现行时刻待核实。"],
                queries=[item.query],
            )
            task = SearchTaskResult(
                query=item.query,
                reason=item.reason,
                status="success",
                source_urls=[src.url],
            )
            branch = BranchResult(task=task, sources=[src])
            branches.append(branch)
            parents.append(
                self.deliver(
                    "search.returned", "search", "coordinator", branch, assignment
                )
            )
        self.inputs = WritingInput(
            question="班次？", plan=plan, evidence=merge_branches(plan.goal, branches)
        )
        self.collected = self.deliver(
            "evidence.collected", "coordinator", "analyst", self.inputs, *parents
        )
        self.memo = Memo(
            findings=[Finding(point="时刻", answer="待核实", evidence_ids=[1])]
        )

    def deliver(self, kind, sender, recipient, payload, *parents):
        message = self.bus.send(kind, sender, recipient, payload, *parents)
        self.bus.receive(message, recipient, kind)
        return message

    def test_shared_input_cannot_be_rewritten(self):
        with self.assertRaises(ValueError):
            self.deliver(
                "sources.shared",
                "coordinator",
                "counter",
                self.inputs.model_copy(update={"question": "偷换问题"}),
                self.collected,
            )
        self.deliver(
            "sources.shared", "coordinator", "counter", self.inputs, self.collected
        )

    def test_unavailable_advice_cannot_contain_claims_or_an_unverifiable_calculation(
        self,
    ):
        shared = self.deliver(
            "sources.shared", "coordinator", "counter", self.inputs, self.collected
        )
        wrong = self.memo.model_copy(deep=True)
        wrong.findings[0].evidence_ids = [999]
        for memo in (
            wrong,
            self.memo.model_copy(update={"available": False}),
            Memo(calculations=[{"request": {}, "result": {"ok": True}}]),
        ):
            with self.assertRaises(ValueError):
                self.deliver("checks.prepared", "counter", "writer", memo, shared)
        with self.assertRaises(ValueError):
            self.deliver(
                "checks.prepared", "counter", "writer", self.memo, self.collected
            )
        self.deliver(
            "checks.prepared", "counter", "writer", Memo(available=False), shared
        )

    def test_composer_needs_two_receipts_and_in_range_source_ids(self):
        shared = self.deliver(
            "sources.shared", "coordinator", "counter", self.inputs, self.collected
        )
        lead = self.deliver(
            "answers.prepared", "analyst", "writer", self.memo, self.collected
        )
        check = self.deliver("checks.prepared", "counter", "writer", self.memo, shared)
        draft = ReportDraft(
            **{
                k: ReportSection(text="待核实", source_ids=[1])
                for k in ReportDraft.model_fields
            }
        )
        for parents in ((lead,), (check,), (lead, lead), (self.collected, check)):
            with self.assertRaises(ValueError):
                self.deliver("team.composed", "writer", "renderer", draft, *parents)
        bad = draft.model_copy(deep=True)
        bad.conclusion.source_ids = [3]
        with self.assertRaises(ValueError):
            self.deliver("team.composed", "writer", "renderer", bad, lead, check)
        self.deliver("team.composed", "writer", "renderer", draft, lead, check)
