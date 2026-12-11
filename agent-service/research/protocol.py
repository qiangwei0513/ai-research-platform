"""Versioned, in-process handoffs. Only message headers leave the workflow."""

from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from research.evidence_types import EvidenceLedger
from research.factual_editor import accepted_edit, apply_edits
from research.numeric_evidence import numeric_hints
from research.review_types import ReviewReceipt
from research.schemas import (
    ReportDraft,
    SearchBundle,
    SearchItem,
    SearchPlan,
    SearchSource,
    SearchTaskResult,
    validate_search_plan,
)
from research.source_merge import merge_branches
from research.team_evidence import Memo, evidence_passages, valid_memo
from research.telemetry import log_event, measurement
from research.writer_agent import prepare_sources


class BranchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: SearchTaskResult
    sources: list[SearchSource]


class WritingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=5000)
    plan: SearchPlan
    evidence: SearchBundle


Role = Literal[
    "planner",
    "coordinator",
    "human",
    "search",
    "analyst",
    "writer",
    "editor",
    "renderer",
    "counter",
]
Kind = Literal[
    "plan.created",
    "plan.review_requested",
    "plan.approved",
    "search.assigned",
    "search.returned",
    "evidence.collected",
    "evidence.ready",
    "draft.proposed",
    "draft.reviewed",
    "report.drafted",
    "sources.shared",
    "answers.prepared",
    "checks.prepared",
    "team.composed",
]
# Sender, recipient and payload schema for each operation.
ROUTES = {
    "plan.created": ("planner", "coordinator", SearchPlan),
    "plan.review_requested": ("coordinator", "human", SearchPlan),
    "plan.approved": ("human", "coordinator", SearchPlan),
    "search.assigned": ("coordinator", "search", SearchItem),
    "search.returned": ("search", "coordinator", BranchResult),
    "evidence.collected": ("coordinator", "analyst", WritingInput),
    "evidence.ready": ("analyst", "writer", EvidenceLedger),
    "draft.proposed": ("writer", "editor", ReportDraft),
    "draft.reviewed": ("editor", "writer", ReviewReceipt),
    "report.drafted": ("writer", "renderer", ReportDraft),
    "sources.shared": ("coordinator", "counter", WritingInput),
    "answers.prepared": ("analyst", "writer", Memo),
    "checks.prepared": ("counter", "writer", Memo),
    "team.composed": ("writer", "renderer", ReportDraft),
}


class MessageHeader(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: Literal["3.0", "4.0"] = "3.0"
    task_id: str = Field(min_length=1, max_length=64)
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    message_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    parents: tuple[str, ...] = Field(default=(), max_length=3)
    kind: Kind
    sender: Role
    recipient: Role
    created_at: datetime


class Message(MessageHeader):
    payload: dict


class Handoffs:
    """One ledger per execution (including each phase and retry). No global mailbox."""

    def __init__(self, task_id: str | None = None, *, version="3.0"):
        self.version = version
        observed = measurement.get()
        self.run_id = uuid4().hex
        self.task_id = (
            task_id
            or (observed and (observed.task_id or observed.request_id))
            or self.run_id
        )
        self._accepted: dict[str, MessageHeader] = {}
        self._payloads: dict[str, BaseModel] = {}

    @property
    def headers(self) -> list[MessageHeader]:
        return list(self._accepted.values())

    def send(
        self,
        kind: Kind,
        sender: Role,
        recipient: Role,
        payload: BaseModel,
        *parents: Message,
    ) -> Message:
        return Message(
            version=self.version,
            task_id=self.task_id,
            run_id=self.run_id,
            message_id=uuid4().hex,
            parents=tuple(p.message_id for p in parents),
            kind=kind,
            sender=sender,
            recipient=recipient,
            created_at=datetime.now(UTC),
            payload=payload.model_dump(mode="json"),
        )

    def receive(self, message: Message, recipient: Role, expected: Kind):
        """Validate at the recipient before exposing a typed payload or recording delivery."""
        if message.version != self.version:
            raise ValueError("消息版本与本次工作流不一致")
        team_only = {
            "sources.shared",
            "answers.prepared",
            "checks.prepared",
            "team.composed",
        }
        old_only = {
            "evidence.ready",
            "draft.proposed",
            "draft.reviewed",
            "report.drafted",
        }
        if (expected in team_only and self.version != "4.0") or (
            expected in old_only and self.version == "4.0"
        ):
            raise ValueError("此版本不使用该交接")
        sender, target, schema = ROUTES[expected]
        if (message.kind, message.sender, message.recipient) != (
            expected,
            sender,
            target,
        ) or recipient != target:
            raise ValueError("消息类型或角色路由不匹配")
        if message.run_id != self.run_id or message.task_id != self.task_id:
            raise ValueError("消息不属于本次执行")
        if message.message_id in self._accepted:
            raise ValueError("拒绝重复交付消息")
        if len(message.parents) != len(set(message.parents)) or any(
            p not in self._accepted for p in message.parents
        ):
            raise ValueError("父消息缺失或重复")
        if expected in (
            "plan.review_requested",
            "evidence.collected",
            "evidence.ready",
            "draft.proposed",
            "draft.reviewed",
            "report.drafted",
            "sources.shared",
            "answers.prepared",
            "checks.prepared",
            "team.composed",
        ) and any(header.kind == expected for header in self._accepted.values()):
            raise ValueError("此交接在一次执行中只能接收一次")
        data = schema.model_validate(message.payload, extra="forbid")
        if isinstance(data, SearchPlan):
            validate_search_plan(data)
        parents = [self._accepted[p] for p in message.parents]
        payloads = [self._payloads[p] for p in message.parents]
        if expected in ("plan.created", "plan.approved"):
            valid = not parents and not self._accepted
        elif expected == "plan.review_requested":
            valid = (
                len(parents) == 1
                and parents[0].kind == "plan.created"
                and data == payloads[0]
            )
        elif expected == "search.assigned":
            valid = (
                len(parents) == 1
                and parents[0].kind in ("plan.created", "plan.approved")
                and data in payloads[0].searches
                and not any(
                    h.kind == expected
                    and h.parents == message.parents
                    and self._payloads[h.message_id] == data
                    for h in self._accepted.values()
                )
            )
        elif expected == "search.returned":
            valid = (
                len(parents) == 1
                and parents[0].kind == "search.assigned"
                and data.task.query == payloads[0].query
                and data.task.reason == payloads[0].reason
                and not any(
                    h.kind == expected and h.parents == message.parents
                    for h in self._accepted.values()
                )
            )
        elif expected == "evidence.collected":
            returned = {
                h.message_id
                for h in self._accepted.values()
                if h.kind == "search.returned"
            }
            roots = [
                self._payloads[h.message_id]
                for h in self._accepted.values()
                if h.kind in ("plan.created", "plan.approved")
            ]
            valid = (
                len(roots) == 1
                and data.plan == roots[0]
                and len(parents) == len(data.plan.searches)
                and set(message.parents) == returned
                and data.evidence.goal == data.plan.goal
                and data.evidence == merge_branches(data.plan.goal, payloads)
                and [t.query for t in data.evidence.tasks]
                == [item.query for item in data.plan.searches]
            )
        elif expected == "sources.shared":
            valid = (
                len(parents) == 1
                and parents[0].kind == "evidence.collected"
                and data == payloads[0]
            )
        elif expected in ("answers.prepared", "checks.prepared"):
            from research.claim_team import validate_calculations

            origin = (
                "sources.shared"
                if expected == "checks.prepared"
                else "evidence.collected"
            )
            valid = len(parents) == 1 and parents[0].kind == origin
            if valid:
                sources = prepare_sources(payloads[0].evidence)
                valid = valid_memo(
                    data, evidence_passages(sources)
                ) and validate_calculations(data, sources)
        elif expected == "team.composed":
            valid = [p.kind for p in parents] == ["answers.prepared", "checks.prepared"]
            if valid:
                material = next(
                    self._payloads[k]
                    for k, h in self._accepted.items()
                    if h.kind == "evidence.collected"
                )
                n = len(prepare_sources(material.evidence))
                valid = all(all(1 <= i <= n for i in sec.source_ids) for _, sec in data)
        elif expected == "evidence.ready":
            valid = len(parents) == 1 and parents[0].kind == "evidence.collected"
            if valid:
                materials = {
                    s["id"]: s["snippets"]
                    for s in prepare_sources(payloads[0].evidence)
                }
                valid = (
                    bool(data.records)
                    and all(
                        r.quote.strip()
                        and any(
                            r.quote in part for part in materials.get(r.source_id, ())
                        )
                        for r in data.records
                    )
                    and all(f in payloads[0].question for f in data.facets)
                )
        elif expected == "draft.proposed":
            valid = len(parents) == 1 and parents[0].kind == "evidence.ready"
        elif expected == "draft.reviewed":
            valid = len(parents) == 1 and parents[0].kind == "draft.proposed"
            if valid:
                upstream = next(
                    self._payloads[k]
                    for k, h in self._accepted.items()
                    if h.kind == "evidence.collected"
                )
                sources = prepare_sources(upstream.evidence)
                hints = numeric_hints(upstream.question, sources)
                valid = (
                    (data.status == "reviewed" or not data.edits)
                    and {k: v.model_dump() for k, v in data.prior_sections.items()}
                    == {
                        e.section: getattr(payloads[0], e.section).model_dump()
                        for e in data.edits
                    }
                    and len({e.section for e in data.edits}) == len(data.edits)
                    and all(
                        accepted_edit(e, upstream.question, sources, hints)
                        for e in data.edits
                    )
                )
        else:
            valid = len(parents) == 1 and parents[0].kind == "draft.reviewed"
            if valid:
                original = self._payloads[parents[0].parents[0]]
                valid = data == apply_edits(original, payloads[0])
        if not valid:
            raise ValueError("消息不符合当前流程或与上游载荷不一致")
        header = MessageHeader.model_validate(message.model_dump(exclude={"payload"}))
        self._accepted[header.message_id] = header
        self._payloads[header.message_id] = data
        log_event(
            "agent_handoff",
            **{
                k: v
                for k, v in header.model_dump(mode="json").items()
                if k != "task_id"
            },
            workflow_task_id=self.task_id,
        )
        return data
