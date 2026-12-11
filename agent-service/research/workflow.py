import asyncio
import os
from datetime import UTC, datetime
from time import perf_counter

from pydantic import BaseModel

from research.cache import bypass_search_cache, needs_fresh_search
from research.evidence_agent import build_evidence
from research.factual_editor import apply_edits, inspect_draft
from research.planner_agent import create_plan
from research.progress import emit_progress
from research.protocol import Handoffs, MessageHeader, WritingInput
from research.review_types import ReviewReceipt
from research.schemas import AgentRun, SearchBundle, SearchPlan
from research.searcher import collect_search_results
from research.telemetry import log_event
from research.timeouts import (
    PLANNER_TIMEOUT,
    RESEARCH_TIMEOUT,
    SEARCH_STAGE_TIMEOUT,
    WRITER_TIMEOUT,
)
from research.writer_agent import draft_report, prepare_sources, render_report


class WorkflowResult(BaseModel):
    result: str
    plan: SearchPlan
    search: SearchBundle
    runs: list[AgentRun]
    messages: list[MessageHeader]


class PlanWorkflowResult(BaseModel):
    result: str = ""
    plan: SearchPlan
    runs: list[AgentRun]
    messages: list[MessageHeader]


class WorkflowError(Exception):
    def __init__(self, code: str, stage: str, message: str):
        super().__init__(message)
        self.code = code
        self.stage = stage
        self.runs: list[AgentRun] = []
        self.messages: list[MessageHeader] = []


class WorkflowTimeout(TimeoutError):
    def __init__(self, stage: str):
        super().__init__(f"研究流程在 {stage} 阶段超时，请稍后重试")
        self.stage = stage
        self.runs: list[AgentRun] = []
        self.messages: list[MessageHeader] = []


async def run_research_workflow(
    query: str, *, fresh: bool = False, profile=None
) -> WorkflowResult:
    """Uninterrupted planning, retrieval, evidence analysis, and writing."""
    return await _workflow(query, fresh=fresh, profile=profile)


async def run_plan_workflow(query: str) -> PlanWorkflowResult:
    """Generate only the proposal, without searching or reserving an execution slot for review."""
    return await _workflow(query, plan_only=True)


async def resume_research_workflow(
    query: str, plan: SearchPlan, *, fresh: bool = False
) -> WorkflowResult:
    """Run the reviewed plan verbatim; the caller owns the durable review checkpoint."""
    return await _workflow(query, fresh=fresh, approved_plan=plan)


async def _workflow(
    query: str, *, fresh=False, plan_only=False, approved_plan=None, profile=None
):
    query = query.strip()
    if not 1 <= len(query) <= 5000:
        raise ValueError("研究问题长度必须在 1～5000 字符之间")

    profile = profile or os.getenv("RESEARCH_FLOW_PROFILE", "v3")
    if profile not in {"v3", "v4", "v4.1"}:
        raise ValueError("未知研究流程版本")
    use_team = profile in {"v4", "v4.1"}
    handoffs = Handoffs(version="4.0" if use_team else "3.0")
    overall_started = perf_counter()
    current_stage = "planner"
    runs: list[AgentRun] = []
    cache_token = bypass_search_cache.set(
        fresh or bypass_search_cache.get() or needs_fresh_search(query)
    )

    def log(stage, status, started, detail=""):
        log_event(
            "stage",
            stage=stage,
            status=status,
            duration_ms=round((perf_counter() - started) * 1000),
            detail=detail,
        )

    async def run_stage(name, timeout, action):
        nonlocal current_stage
        current_stage = name
        started = perf_counter()
        log(name, "started", started)
        run = AgentRun(
            stage=name,
            status="running",
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )
        runs.append(run)
        try:
            if name != "search":
                await emit_progress(name, 0, 1)
            async with asyncio.timeout(timeout):
                value = await action()
        except asyncio.CancelledError:
            run.status = "cancelled"
            run.error_code = "cancelled"
            log(name, "cancelled", started)
            raise
        except TimeoutError:
            run.status = "failed"
            run.error_code = "research_timeout"
            log(name, "failed", started, "reason=timeout")
            raise WorkflowTimeout(name) from None
        except WorkflowError as exc:
            run.status = "failed"
            run.error_code = exc.code
            log(name, "failed", started, f"reason={exc.code}")
            raise
        except Exception as exc:  # noqa: BLE001 -- redact provider errors at stage boundary
            run.status = "failed"
            run.error_code = "stage_failed"
            # 记录异常类型，避免将模型服务原始响应或凭据写入日志。
            log(name, "failed", started, f"reason={type(exc).__name__}")
            raise WorkflowError(
                "stage_failed", name, f"{name} 阶段执行失败，请查看服务端阶段日志"
            ) from None
        finally:
            run.finished_at = datetime.now(UTC)
        run.status = "succeeded"
        log(name, "completed", started)
        if name != "search":
            await emit_progress(name, 1, 1)
        return value

    async def search(plan, root):
        bundle, replies = await collect_search_results(
            plan, handoffs, root, concurrency=2
        )
        if bundle.status == "failed":
            raise WorkflowError(
                "search_failed",
                "search",
                "全部搜索任务失败，未生成报告；这不表示不存在相关资料",
            )
        try:
            prepare_sources(bundle)
        except ValueError:
            raise WorkflowError(
                "no_sources", "search", "本次未获得可用于写作的搜索片段，未生成报告"
            ) from None
        log_event("search_bundle", status=bundle.status, sources=len(bundle.sources))
        material = WritingInput(question=query, plan=plan, evidence=bundle)
        collected = handoffs.send(
            "evidence.collected", "coordinator", "analyst", material, *replies
        )
        verified_input = handoffs.receive(collected, "analyst", "evidence.collected")
        if use_team:
            from research.claim_team import make_memo
            from research.team_evidence import evidence_passages

            shared = handoffs.send(
                "sources.shared", "coordinator", "counter", verified_input, collected
            )
            counter_input = handoffs.receive(shared, "counter", "sources.shared")
            sources = prepare_sources(verified_input.evidence)
            passages = evidence_passages(sources)
            lead = await make_memo(verified_input.question, sources, passages)
            answers = handoffs.send(
                "answers.prepared", "analyst", "writer", lead, collected
            )
            counter = await make_memo(
                counter_input.question, sources, passages, counter=True
            )
            checks = handoffs.send(
                "checks.prepared", "counter", "writer", counter, shared
            )
            return verified_input, passages, answers, checks
        ledger = await build_evidence(
            verified_input.question, prepare_sources(verified_input.evidence)
        )
        ready = handoffs.send("evidence.ready", "analyst", "writer", ledger, collected)
        return verified_input, ready

    async def write(material):
        if use_team:
            from research.claim_team import compose
            from research.team_evidence import TeamEvidence

            data, passages, answers, checks = material
            a = handoffs.receive(answers, "writer", "answers.prepared")
            b = handoffs.receive(checks, "writer", "checks.prepared")
            src = prepare_sources(data.evidence)
            final, composition = await compose(
                data.question,
                src,
                passages,
                [a, b],
                data.plan if approved_plan is not None else None,
            )
            delivery = None
            if profile == "v4.1":
                from research.delivery_review import review_delivery

                final, delivery = review_delivery(
                    final, data.question, src, passages, [a, b]
                )
            msg = handoffs.send(
                "team.composed", "writer", "renderer", final, answers, checks
            )
            draft = handoffs.receive(msg, "renderer", "team.composed")
            audit = TeamEvidence(
                passages=passages,
                answers=a,
                checks=b,
                composition=composition,
                delivery=delivery,
            )
            return render_report(draft, src, data.evidence), data.evidence.model_copy(
                update={"team_evidence": audit}
            )
        end = perf_counter() + WRITER_TIMEOUT - 2.0
        data, ready = material
        ledger = handoffs.receive(ready, "writer", "evidence.ready")
        bundle = data.evidence.model_copy(update={"evidence_review": ledger})
        draft = await draft_report(
            data.question,
            data.plan,
            bundle,
            reviewed=approved_plan is not None,
            independent_review=True,
        )
        proposed = handoffs.send("draft.proposed", "writer", "editor", draft, ready)
        first = handoffs.receive(proposed, "editor", "draft.proposed")
        receipt = ReviewReceipt(status="unavailable")
        remaining = end - perf_counter()
        if remaining > 1:
            try:
                async with asyncio.timeout(remaining):
                    receipt = await inspect_draft(
                        data.question, prepare_sources(bundle), first
                    )
            except TimeoutError:
                log_event("factual_editor_unavailable", error_type="TimeoutError")
        checked = handoffs.send("draft.reviewed", "editor", "writer", receipt, proposed)
        checked_receipt = handoffs.receive(checked, "writer", "draft.reviewed")
        final = apply_edits(first, checked_receipt)
        bundle = bundle.model_copy(update={"editor_review": checked_receipt})
        reply = handoffs.send("report.drafted", "writer", "renderer", final, checked)
        validated = handoffs.receive(reply, "renderer", "report.drafted")
        report = render_report(validated, prepare_sources(data.evidence), data.evidence)
        if not isinstance(report, str) or not report.strip():
            raise WorkflowError("empty_report", "writer", "Writer 返回了空报告")
        return report, bundle

    log("workflow", "started", overall_started)
    try:
        async with asyncio.timeout(RESEARCH_TIMEOUT):
            if approved_plan is None:
                planner = create_plan
                if use_team:
                    from research.structured_recovery import create_robust_plan

                    planner = create_robust_plan
                proposal = await run_stage(
                    "planner", PLANNER_TIMEOUT, lambda: planner(query)
                )
                root = handoffs.send("plan.created", "planner", "coordinator", proposal)
            else:
                root = handoffs.send(
                    "plan.approved", "human", "coordinator", approved_plan
                )
            plan = handoffs.receive(root, "coordinator", root.kind)
            if plan_only:
                request = handoffs.send(
                    "plan.review_requested", "coordinator", "human", plan, root
                )
                proposal = handoffs.receive(request, "human", "plan.review_requested")
                outcome = PlanWorkflowResult(
                    plan=proposal, runs=runs, messages=handoffs.headers
                )
            else:
                evidence = await run_stage(
                    "search", SEARCH_STAGE_TIMEOUT, lambda: search(plan, root)
                )
                report, bundle = await run_stage(
                    "writer", WRITER_TIMEOUT, lambda: write(evidence)
                )
                outcome = WorkflowResult(
                    result=report,
                    plan=plan,
                    search=bundle,
                    runs=runs,
                    messages=handoffs.headers,
                )
    except WorkflowTimeout as exc:
        exc.runs = runs
        exc.messages = handoffs.headers
        log(
            "workflow",
            "failed",
            overall_started,
            f"reason=stage_timeout stage_at_failure={current_stage}",
        )
        raise
    except TimeoutError:
        log(
            "workflow",
            "failed",
            overall_started,
            f"reason=overall_timeout stage_at_failure={current_stage}",
        )
        exc = WorkflowTimeout(current_stage)
        exc.runs = runs
        exc.messages = handoffs.headers
        raise exc from None
    except asyncio.CancelledError:
        log("workflow", "cancelled", overall_started)
        raise
    except WorkflowError as exc:
        exc.runs = runs
        exc.messages = handoffs.headers
        log("workflow", "failed", overall_started, f"reason={exc.code}")
        raise
    finally:
        bypass_search_cache.reset(cache_token)
    log("workflow", "completed", overall_started)
    return outcome
