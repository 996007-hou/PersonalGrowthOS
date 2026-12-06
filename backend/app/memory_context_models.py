"""Read-only memory-context requests; the identity digest binds one reading round."""

from typing import Annotated
from uuid import UUID

from pydantic import Field, model_validator

from backend.app.models import Revision, StrictModel

HexDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ContextIdentity(StrictModel):
    request_id: UUID
    goal_id: UUID
    task_id: UUID | None = None
    expression: str = Field(min_length=1, max_length=500)
    expected_revision: Revision


class MemoryContextPreview(ContextIdentity):
    offset: int = Field(default=0, strict=True, ge=0, le=1000000)
    limit: int = Field(default=5, strict=True, ge=1, le=5)


class ContextSelection(StrictModel):
    memory_id: UUID
    version: int = Field(strict=True, ge=1)
    basis_digest: HexDigest
    ambiguity_digest: HexDigest | None = None


class MemoryContextVerify(ContextIdentity):
    request_digest: HexDigest
    selections: list[ContextSelection] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def unique_selections(self):
        ids = [item.memory_id for item in self.selections]
        if len(ids) != len(set(ids)):
            raise ValueError("Selection memory ids must be unique")
        return self
