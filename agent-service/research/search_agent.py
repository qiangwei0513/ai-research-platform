"""Run the approved retrieval operation exactly once per branch.

The plan is model-generated. The reference material stays verbatim; a single
Evidence Analyst reads the combined material after all search branches return.
"""

import asyncio

from research.schemas import SearchItem, SearchSource, SearchTaskResult
from research.telemetry import log_event
from research.timeouts import SEARCH_AGENT_TIMEOUT
from research.web_search import fetch_web_results


async def run_search_task(
    item: SearchItem,
) -> tuple[SearchTaskResult, list[SearchSource]]:
    if not item.query.strip() or not item.reason.strip():
        raise ValueError("搜索词和搜索目的不能为空")
    async with asyncio.timeout(SEARCH_AGENT_TIMEOUT):
        data = await fetch_web_results(item.query)
    sources = [
        SearchSource(
            title=hit["title"],
            url=hit["url"],
            snippets=[hit["content"]],
            queries=[data["query"]],
        )
        for hit in data["results"]
    ]
    task = SearchTaskResult(
        query=item.query,
        reason=item.reason,
        status="success" if sources else "empty",
        source_urls=list(dict.fromkeys(s.url for s in sources)),
        executed_queries=[data["query"]],
        cache_status=data.get("cache_status"),
        fetched_at=data.get("fetched_at"),
    )
    log_event("retrieval_finished", status=task.status, sources=len(sources))
    return task, sources
