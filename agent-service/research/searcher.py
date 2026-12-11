import asyncio

from research.schemas import (
    SearchBundle,
    SearchItem,
    SearchPlan,
    SearchSource,
    SearchTaskResult,
)
from research.search_agent import run_search_task
from research.progress import emit_progress
from research.telemetry import log_event
from research.protocol import BranchResult, Handoffs, Message


async def execute_search_plan(
    plan: SearchPlan,
    concurrency: int = 2,
) -> SearchBundle:
    """Standalone convenience entry point for an already provided plan."""
    handoffs = Handoffs()
    root = handoffs.send("plan.approved", "human", "coordinator", plan)
    plan = handoffs.receive(root, "coordinator", "plan.approved")
    bundle, _ = await collect_search_results(plan, handoffs, root, concurrency)
    return bundle


async def collect_search_results(
    plan: SearchPlan, handoffs: Handoffs, root: Message, concurrency: int = 2
) -> tuple[SearchBundle, list[Message]]:
    if not 2 <= len(plan.searches) <= 3:
        raise ValueError("搜索计划必须包含 2～3 个任务")

    if concurrency < 1:
        raise ValueError("并发数必须大于 0")

    # 控制这一次研究中同时执行的搜索数量。
    semaphore = asyncio.Semaphore(concurrency)
    completed = 0
    progress_lock = asyncio.Lock()
    await emit_progress("search", 0, len(plan.searches))

    async def search_one(item: SearchItem):
        nonlocal completed
        assignment = handoffs.send("search.assigned", "coordinator", "search", item, root)
        item = handoffs.receive(assignment, "search", "search.assigned")
        async with semaphore:
            log_event("search_started")

            try:
                task, sources = await run_search_task(item)

                log_event("search_finished", status=task.status)

            except Exception as exc:
                # 一个搜索失败，保留错误，让其他搜索继续。
                log_event("search_failed", error_type=type(exc).__name__)

                task = SearchTaskResult(
                    query=item.query,
                    reason=item.reason,
                    status="failed",
                    error=f"搜索任务失败（{type(exc).__name__}）",
                )

                sources = []
            # Count finished sub-tasks, including failed/empty searches. Serialise
            # emission too: queue backpressure must not reorder 1/3 and 2/3.
            async with progress_lock:
                completed += 1
                await emit_progress("search", completed, len(plan.searches))
            reply = handoffs.send("search.returned", "search", "coordinator", BranchResult(task=task, sources=sources), assignment)
            return handoffs.receive(reply, "coordinator", "search.returned"), reply

    # 同时调度任务，并等待它们全部结束。
    outcomes = await asyncio.gather(
        *(search_one(item) for item in plan.searches)
    )

    tasks = []
    sources_by_url: dict[str, SearchSource] = {}

    # 按 URL 合并资料。
    for branch, _ in outcomes:
        tasks.append(branch.task)

        for source in branch.sources:
            existing = sources_by_url.get(source.url)

            if existing is None:
                sources_by_url[source.url] = source.model_copy(deep=True)
                continue

            for query in source.queries:
                if query not in existing.queries:
                    existing.queries.append(query)

            for snippet in source.snippets:
                if snippet not in existing.snippets:
                    existing.snippets.append(snippet)

    merged_sources = list(sources_by_url.values())
    failed_count = sum(task.status == "failed" for task in tasks)

    if failed_count == len(tasks):
        status = "failed"
    elif failed_count > 0:
        status = "partial"
    elif not merged_sources:
        status = "empty"
    else:
        status = "completed"

    print(
        f"[searcher] 汇总完成：状态={status}，"
        f"失败任务={failed_count}，"
        f"去重后来源={len(merged_sources)}",
        flush=True,
    )

    return SearchBundle(
        goal=plan.goal,
        status=status,
        tasks=tasks,
        sources=merged_sources,
    ), [reply for _, reply in outcomes]
