"""Raw inputs are preserved; manual facts remain separate from task estimates."""

from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, field_validator, model_validator

from backend.app.models import LocalDate, Minutes, Revision, StrictModel


class CreateRecord(StrictModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    raw_text: str = Field(min_length=1, max_length=10000)
    occurred_on: LocalDate | None = None
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    expected_revision: Revision

    @field_validator("raw_text")
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError("Write something before saving")
        return value


class RecordFact(StrictModel):
    statement: str = Field(min_length=1, max_length=10000)
    occurred_on: LocalDate | None = None
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    goal_id: UUID | None = None
    task_id: UUID | None = None
    duration_minutes: Minutes | None = None
    task_status: Literal["keep", "in_progress", "done"] = "keep"

    @model_validator(mode="after")
    def scope(self):
        if self.task_id is not None and self.goal_id is None:
            raise ValueError("Choose the goal for this task")
        if self.task_id is None and self.task_status != "keep":
            raise ValueError("Task changes require a task")
        return self


class CreateRecordProposal(StrictModel):
    fact: RecordFact
    expected_revision: Revision
    replaces_proposal_id: UUID | None = None


class CreateRecordRevision(CreateRecord):
    replaces_proposal_id: UUID | None = None


class AnalyzeRecord(StrictModel):
    expected_revision: Revision
