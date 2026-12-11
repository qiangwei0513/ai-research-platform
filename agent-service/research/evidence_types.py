"""Transport types for a source-checked evidence handoff."""

from pydantic import BaseModel, ConfigDict, Field


class EvidenceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: int
    quote: str


class EvidenceLedger(BaseModel):
    """Only original question spans and verified source excerpts reach the writer."""

    model_config = ConfigDict(extra="forbid")
    facets: list[str] = Field(max_length=6)
    records: list[EvidenceRecord] = Field(min_length=1, max_length=36)
    fallback: bool
    rejected_records: int = Field(ge=0)
