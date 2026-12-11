"""Build the canonical source bundle from the ordered branch replies."""

from research.schemas import SearchBundle, SearchSource


def merge_branches(goal, branches):
    tasks = []
    sources_by_url: dict[str, SearchSource] = {}

    # 按 URL 合并资料。
    for branch in branches:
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

    return SearchBundle(goal=goal, status=status, tasks=tasks, sources=merged_sources)
