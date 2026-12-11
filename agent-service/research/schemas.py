from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from research.evidence_types import EvidenceLedger
from research.review_types import ReviewReceipt
from research.team_evidence import TeamEvidence


class SearchItem(BaseModel):
    query: str = Field(description="用于搜索引擎的查询词")
    reason: str = Field(description="为什么执行这次搜索，它要解决什么子问题")


class SearchPlan(BaseModel):
    goal: str = Field(description="对用户研究目标的简短概括")
    searches: list[SearchItem] = Field(description="2～3 个互补的搜索任务")


class SearchTaskResult(BaseModel):
    query: str
    reason: str
    status: Literal["success", "empty", "failed"]
    source_urls: list[str] = Field(default_factory=list)
    executed_queries: list[str] = Field(default_factory=list)
    summary: str | None = None
    error: str | None = None
    cache_status: str | None = None
    fetched_at: str | None = None


class SearchSource(BaseModel):
    title: str
    url: str
    snippets: list[str]
    queries: list[str]


class SearchBundle(BaseModel):
    goal: str
    status: Literal["completed", "partial", "empty", "failed"]
    tasks: list[SearchTaskResult]
    sources: list[SearchSource]
    evidence_review: EvidenceLedger | None = None
    editor_review: ReviewReceipt | None = None
    team_evidence: TeamEvidence | None = None


class ReportSection(BaseModel):
    text: str = Field(description="本节正文，使用中文纯文本，不包含链接或引用编号")
    source_ids: list[int] = Field(
        description="支持本节内容的来源编号；无依据时用空列表"
    )


class ReportDraft(BaseModel):
    conclusion: ReportSection
    analysis: ReportSection
    applicability: ReportSection
    limitations: ReportSection


class AgentRun(BaseModel):
    stage: str
    status: Literal["running", "succeeded", "failed", "cancelled"]
    started_at: datetime
    finished_at: datetime
    error_code: str = ""


def validate_search_plan(plan: SearchPlan) -> SearchPlan:
    """Identical business constraints for model plans and human-approved plans."""
    if not 1 <= len(plan.goal.strip()) <= 2000:
        raise ValueError("研究目标必须为 1～2000 字符")
    if not 2 <= len(plan.searches) <= 3:
        raise ValueError("搜索计划必须包含 2～3 个任务")
    for item in plan.searches:
        if (
            not 1 <= len(item.query.strip()) <= 500
            or not 1 <= len(item.reason.strip()) <= 1000
        ):
            raise ValueError("搜索词必须为 1～500 字符，搜索理由必须为 1～1000 字符")
    queries = [item.query.strip().casefold() for item in plan.searches]
    if len(set(queries)) != len(queries):
        raise ValueError("搜索计划包含重复的搜索词")
    return plan
