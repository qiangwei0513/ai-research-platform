"""Deterministic contract and wiring tests. No external services, keys or model calls."""

import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError

from main import ResearchRequest, app
from research.evidence_types import EvidenceLedger, EvidenceRecord
from research.protocol import BranchResult, Handoffs, Message, WritingInput
from research.telemetry import RequestTelemetry, measurement
from research.schemas import (
    ReportDraft,
    ReportSection,
    SearchBundle,
    SearchItem,
    SearchPlan,
    SearchSource,
    SearchTaskResult,
)
from research.workflow import WorkflowError, run_research_workflow


def example_plan(first="学费"):
    return SearchPlan(
        goal="比较交换项目",
        searches=[
            SearchItem(query=first, reason="核对费用"),
            SearchItem(query="住宿安排", reason="核对住宿"),
        ],
    )


async def search_fixture(item):
    source = SearchSource(
        title=item.query,
        url="https://example.org/" + ("fee" if "费" in item.query else "rooms"),
        snippets=["固定课程资料片段"],
        queries=[item.query],
    )
    return (
        SearchTaskResult(
            query=item.query,
            reason=item.reason,
            status="success",
            source_urls=[source.url],
        ),
        [source],
    )


def draft_fixture():
    section = ReportSection(text="根据提供的课程资料比较交换项目。", source_ids=[1])
    return ReportDraft(
        conclusion=section, analysis=section, applicability=section, limitations=section
    )


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.bus = Handoffs("task-one")
        self.plan = example_plan()
        self.root = self.bus.send("plan.created", "planner", "coordinator", self.plan)
        self.bus.receive(self.root, "coordinator", "plan.created")

    def test_reject_invalid_delivery(self):
        msg = self.bus.send(
            "search.assigned", "coordinator", "search", self.plan.searches[0], self.root
        )
        for values in (
            {"sender": "writer"},
            {"task_id": "other"},
            {"run_id": "a" * 32},
            {"parents": ("unknown",)},
            {"kind": "search.returned"},
            {"payload": {"reason": "无搜索词"}},
            {"payload": {"query": "未授权的搜索", "reason": "不同问题"}},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.bus.receive(
                    Message.model_validate({**msg.model_dump(), **values}),
                    "search",
                    "search.assigned",
                )
        with self.assertRaises(ValidationError):
            Message.model_validate({**msg.model_dump(), "version": "unknown"})
        self.bus.receive(msg, "search", "search.assigned")
        with self.assertRaises(ValueError):
            self.bus.receive(msg, "search", "search.assigned")
        with self.assertRaises(ValueError):
            self.bus.receive(
                self.bus.send(
                    "search.assigned",
                    "coordinator",
                    "search",
                    self.plan.searches[0],
                    self.root,
                ),
                "search",
                "search.assigned",
            )
        self.assertEqual(len(self.bus.headers), 2)

    def test_all_planned_branches_required_before_writer(self):
        item = self.plan.searches[0]
        task = SearchTaskResult(query=item.query, reason=item.reason, status="empty")
        assigned = self.bus.send(
            "search.assigned", "coordinator", "search", item, self.root
        )
        self.bus.receive(assigned, "search", "search.assigned")
        outcome = self.bus.send(
            "search.returned",
            "search",
            "coordinator",
            BranchResult(task=task, sources=[]),
            assigned,
        )
        self.bus.receive(outcome, "coordinator", "search.returned")
        evidence = SearchBundle(
            goal=self.plan.goal, status="empty", tasks=[task], sources=[]
        )
        msg = self.bus.send(
            "evidence.collected",
            "coordinator",
            "analyst",
            WritingInput(question="题目", plan=self.plan, evidence=evidence),
            outcome,
        )
        with self.assertRaises(ValueError):
            self.bus.receive(msg, "analyst", "evidence.collected")

    def test_merged_evidence_cannot_introduce_an_unreturned_snippet(self):
        from research.source_merge import merge_branches

        parents, branches = [], []
        for item in self.plan.searches:
            a = self.bus.send(
                "search.assigned", "coordinator", "search", item, self.root
            )
            self.bus.receive(a, "search", "search.assigned")
            source = SearchSource(
                title="资料",
                url="https://example.org/source",
                snippets=["真实片段"],
                queries=[item.query],
            )
            task = SearchTaskResult(
                query=item.query,
                reason=item.reason,
                status="success",
                source_urls=[source.url],
            )
            b = BranchResult(task=task, sources=[source])
            r = self.bus.send("search.returned", "search", "coordinator", b, a)
            self.bus.receive(r, "coordinator", "search.returned")
            parents.append(r)
            branches.append(b)
        bundle = merge_branches(self.plan.goal, branches)
        bundle.sources[0].snippets.append("未检索到的片段")
        m = self.bus.send(
            "evidence.collected",
            "coordinator",
            "analyst",
            WritingInput(question="题目", plan=self.plan, evidence=bundle),
            *parents,
        )
        with self.assertRaises(ValueError):
            self.bus.receive(m, "analyst", "evidence.collected")

    def test_invalid_request_phase_and_plan(self):
        original = self.plan.model_dump()
        duplicate = self.plan.model_dump()
        duplicate["searches"][1]["query"] = (
            " " + duplicate["searches"][0]["query"] + " "
        )
        for mode, phase, plan in (
            ("chat", "plan", None),
            ("research", "resume", None),
            ("research", "full", original),
            ("research", "plan", original),
            ("research", "resume", duplicate),
        ):
            with self.subTest(phase=phase), self.assertRaises(ValidationError):
                ResearchRequest(query="交换项目", mode=mode, phase=phase, plan=plan)


class WorkflowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def fixture(query, sources):
            return EvidenceLedger(
                facets=[],
                records=[
                    EvidenceRecord(source_id=s["id"], quote=s["snippets"][0])
                    for s in sources
                ],
                fallback=False,
                rejected_records=0,
            )

        patcher = patch("research.workflow.build_evidence", side_effect=fixture)
        from research.review_types import ReviewReceipt

        editor = patch(
            "research.workflow.inspect_draft",
            AsyncMock(return_value=ReviewReceipt(status="reviewed")),
        )
        editor.start()
        self.addCleanup(editor.stop)
        self.review_spy = patcher.start()
        self.addCleanup(patcher.stop)

    async def test_approved_jobs_keep_fourth_attempt_identity(self):
        seen = []

        async def downstream(scope, receive, send):
            seen.append(measurement.get().attempt)

        app_with_telemetry = RequestTelemetry(downstream)
        for value in (b"4", b"0", b"unexpected"):
            await app_with_telemetry(
                {
                    "type": "http",
                    "path": "/research",
                    "headers": [(b"x-task-attempt", value)],
                },
                None,
                None,
            )
        self.assertEqual(seen, [4, 0, 0])

    async def test_default_path_links_siblings_and_renders(self):
        with (
            patch(
                "research.workflow.create_plan", AsyncMock(return_value=example_plan())
            ),
            patch("research.searcher.run_search_task", side_effect=search_fixture),
            patch(
                "research.workflow.draft_report",
                AsyncMock(return_value=draft_fixture()),
            ),
        ):
            result = await run_research_workflow("题目")
        self.assertTrue(result.result.startswith("# 研究报告"))
        self.assertEqual(
            [r.stage for r in result.runs], ["planner", "search", "writer"]
        )
        kinds = [m.kind for m in result.messages]
        self.assertEqual(kinds.count("search.assigned"), 2)
        self.assertEqual(kinds.count("search.returned"), 2)
        sequence = result.messages[-5:]
        self.assertEqual(
            [m.kind for m in sequence],
            [
                "evidence.collected",
                "evidence.ready",
                "draft.proposed",
                "draft.reviewed",
                "report.drafted",
            ],
        )
        self.assertEqual(
            set(sequence[0].parents),
            {m.message_id for m in result.messages if m.kind == "search.returned"},
        )
        for x, y in zip(sequence[1:], sequence):
            self.assertEqual(x.parents, (y.message_id,))
        self.assertTrue(all("payload" not in m.model_dump() for m in result.messages))

    async def test_http_phases_are_separate_and_preserve_human_edits(self):
        first = example_plan().model_dump()
        edited = example_plan(first="修改后的学费说明").model_dump()
        hdr = {"Accept": "application/x-ndjson", "X-Task-ID": "a" * 32}
        args = {"mode": "research", "query": "调研交换项目"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            with (
                patch(
                    "research.workflow.create_plan",
                    AsyncMock(return_value=SearchPlan(**first)),
                ) as planner,
                patch(
                    "research.searcher.run_search_task", side_effect=search_fixture
                ) as search,
                patch(
                    "research.workflow.draft_report",
                    AsyncMock(return_value=draft_fixture()),
                ) as writer,
            ):
                response = await client.post(
                    "/research/review", json={**args, "phase": "plan"}, headers=hdr
                )
                response.raise_for_status()
                frames = [json.loads(line) for line in response.text.splitlines()]
                result = frames[-1]["data"]
                self.assertEqual(result["result"], "")
                self.assertNotIn("search", result)
                self.assertEqual(result["plan"], first)
                self.assertEqual(
                    [m["kind"] for m in result["messages"]],
                    ["plan.created", "plan.review_requested"],
                )
                self.review_spy.assert_not_called()
                search.assert_not_called()
                writer.assert_not_called()
                response = await client.post(
                    "/research/review",
                    json={**args, "phase": "resume", "plan": edited},
                    headers=hdr,
                )
                response.raise_for_status()
                frames = [json.loads(line) for line in response.text.splitlines()]
                result = frames[-1]["data"]
                planner.assert_awaited_once()
                self.assertCountEqual(
                    [c.args[0].query for c in search.await_args_list],
                    [s["query"] for s in edited["searches"]],
                )
                self.assertEqual(result["plan"], edited)
                self.assertTrue(writer.await_args.kwargs["reviewed"])
                self.assertTrue(result["search"]["evidence_review"]["records"])
                self.assertEqual(result["messages"][0]["kind"], "plan.approved")
                self.assertTrue(
                    all(m["task_id"] == "a" * 32 for m in result["messages"])
                )
                self.assertEqual(
                    [r["stage"] for r in result["runs"]], ["search", "writer"]
                )

    async def test_review_endpoint_rejects_implicit_full_before_execution(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            with patch("main.run_research_workflow", AsyncMock()) as full:
                response = await client.post(
                    "/research/review", json={"query": "题目", "mode": "research"}
                )
                self.assertEqual(response.status_code, 422)
                full.assert_not_called()

    async def test_reject_editor_patch_with_wrong_evidence(self):
        from research.review_types import ReviewReceipt, SectionEdit

        patch_claim = SectionEdit(
            section="analysis",
            replacement="伪造的修改",
            expression="",
            proofs=[EvidenceRecord(source_id=1, quote="原文没有这句话")],
        )
        with (
            patch(
                "research.workflow.create_plan", AsyncMock(return_value=example_plan())
            ),
            patch("research.searcher.run_search_task", side_effect=search_fixture),
            patch(
                "research.workflow.draft_report",
                AsyncMock(return_value=draft_fixture()),
            ),
            patch(
                "research.workflow.inspect_draft",
                AsyncMock(
                    return_value=ReviewReceipt(status="reviewed", edits=[patch_claim])
                ),
            ),
        ):
            with self.assertRaises(WorkflowError):
                await run_research_workflow("题目")

    async def test_reject_fabricated_analyst_message_before_writer(self):
        self.review_spy.side_effect = lambda *args: EvidenceLedger(
            facets=[],
            records=[EvidenceRecord(source_id=1, quote="这句并未出现")],
            fallback=False,
            rejected_records=0,
        )
        with (
            patch(
                "research.workflow.create_plan", AsyncMock(return_value=example_plan())
            ),
            patch("research.searcher.run_search_task", side_effect=search_fixture),
            patch("research.workflow.draft_report", AsyncMock()) as writer,
        ):
            with self.assertRaises(WorkflowError):
                await run_research_workflow("题目")
            writer.assert_not_called()

    async def test_all_failed_records_both_branches_and_skips_writer(self):
        with (
            patch(
                "research.workflow.create_plan", AsyncMock(return_value=example_plan())
            ),
            patch(
                "research.searcher.run_search_task",
                AsyncMock(side_effect=RuntimeError("临时错误")),
            ),
            patch("research.workflow.draft_report", AsyncMock()) as writer,
        ):
            with self.assertRaises(WorkflowError) as failure:
                await run_research_workflow("题目")
        self.assertEqual(failure.exception.code, "search_failed")
        self.assertEqual(
            [m.kind for m in failure.exception.messages].count("search.returned"), 2
        )
        writer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
