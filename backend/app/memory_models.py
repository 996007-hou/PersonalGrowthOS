"""Source-backed memory is proposed and reviewed separately from record facts."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.app.models import Revision, StrictModel

MemoryKind = Literal["stable_preference", "goal_background", "contextual_correction"]


class MemoryDefinition(StrictModel):
    kind: MemoryKind
    content: str = Field(min_length=1, max_length=1000)
    scope: Literal["global", "goal"]
    goal_id: UUID | None = None
    context: str | None = Field(default=None, min_length=1, max_length=500)
    # R1 §2: nullable original misunderstanding; only corrections may record it,
    # and old rows stay null without backfill.
    original_misunderstanding: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def explicit_scope(self):
        if (self.scope == "goal") != (self.goal_id is not None):
            raise ValueError("Goal scope requires a goal; global scope has no goal")
        if self.kind == "goal_background" and self.scope != "goal":
            raise ValueError("Goal background must have a goal scope")
        if (self.kind == "contextual_correction") != (self.context is not None):
            raise ValueError("Only a contextual correction requires a context")
        if self.kind != "contextual_correction" and self.original_misunderstanding is not None:
            raise ValueError(
                "Only a contextual correction may record the original misunderstanding"
            )
        return self


class CreateMemoryProposal(StrictModel):
    expected_revision: Revision
    source_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    definition: MemoryDefinition


class ChangeMemoryProposal(StrictModel):
    expected_revision: Revision
    basis_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    operation: Literal["update", "delete", "disable", "enable"]
    definition: MemoryDefinition | None = None

    @model_validator(mode="after")
    def operation_content(self):
        if (self.operation == "update") != (self.definition is not None):
            raise ValueError("Update requires a definition; other operations accept no definition")
        return self
