"""Explicit compensation scope; historical state is never client input."""

from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from backend.app.models import LocalDate, Revision, StrictModel
from backend.app.time_models import bounded_range


class CreateCompensationProposal(StrictModel):
    mode: Literal["undo", "recover"]
    basis_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_revision: Revision
    from_date: LocalDate | None = None
    until_date: LocalDate | None = None
    recover_task_ids: list[UUID] = Field(default_factory=list, max_length=500)
    replaces_proposal_id: UUID | None = None

    @field_validator("recover_task_ids")
    @classmethod
    def distinct_tasks(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("恢复任务不得重复")
        return value

    @model_validator(mode="after")
    def valid_scope(self):
        if self.mode == "undo":
            if self.from_date is not None or self.until_date is not None or self.recover_task_ids:
                raise ValueError("直接撤销不接受日期或恢复任务")
        else:
            if self.from_date is None or self.until_date is None:
                raise ValueError("请选择明确的未来范围")
            bounded_range(self.from_date, self.until_date)
        return self
