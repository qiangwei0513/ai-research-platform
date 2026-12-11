"""Edits from the independent factual review. Quote provenance and inference are distinct."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from research.evidence_types import EvidenceRecord


class SectionEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section: Literal["conclusion", "analysis", "applicability", "limitations"]
    replacement: str
    proofs: list[EvidenceRecord]
    expression: str  # optional arithmetic using only numbers in cited premises


class EditorProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    edits: list[SectionEdit]


class PriorSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    source_ids: list[int]


class ReviewReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["reviewed", "unavailable"]
    edits: list[SectionEdit] = Field(default_factory=list, max_length=4)
    rejected: int = Field(default=0, ge=0)
    prior_sections: dict[str, PriorSection] = Field(default_factory=dict)
