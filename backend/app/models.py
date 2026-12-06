"""Strict command and proposal models shared by all adapters."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

Minutes = Annotated[int, Field(strict=True, ge=0, le=1440)]
Revision = Annotated[int, Field(strict=True, ge=0)]
Title = Annotated[str, Field(min_length=1, max_length=160)]


def iso_date(value):
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("Use YYYY-MM-DD dates")
    if value[4] != "-" or value[7] != "-":
        raise ValueError("Use YYYY-MM-DD dates")
    return value


LocalDate = Annotated[date, BeforeValidator(iso_date)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CapacityDay(StrictModel):
    local_date: LocalDate
    available_minutes: Minutes


class GoalDraft(StrictModel):
    title: Title
    description: str = Field(default="", max_length=4000)
    deadline: LocalDate
    timezone: Literal["Asia/Shanghai"]
    success_criteria: str = Field(min_length=1, max_length=2000)


class TaskDraft(StrictModel):
    task_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    title: Title
    task_type: str = Field(default="practice", min_length=1, max_length=64)
    estimated_minutes: int = Field(strict=True, ge=1, le=43200)
    estimate_source: Literal["mock", "user", "ai_candidate"] = "user"
    priority: int = Field(default=1, strict=True, ge=1, le=5)
    depends_on: list[str] = Field(default_factory=list, max_length=100)
    due_on: LocalDate | None = None


class PlanEdit(StrictModel):
    goal: GoalDraft
    tasks: list[TaskDraft] = Field(min_length=1, max_length=100)
    availability_days: list[CapacityDay] = Field(min_length=1, max_length=366)


class Allocation(StrictModel):
    task_key: str
    local_date: LocalDate
    planned_minutes: int = Field(strict=True, ge=1, le=1440)
    order: int = Field(strict=True, ge=1)
    locked: bool = Field(default=False, strict=True)


class GoalInputs(StrictModel):
    title: Title | None = None
    deadline: LocalDate | None = None
    timezone: Literal["Asia/Shanghai"] | None = None
    success_criteria: str | None = Field(default=None, min_length=1, max_length=2000)
    availability_days: list[CapacityDay] = Field(default_factory=list, max_length=366)
    tasks: list[TaskDraft] = Field(default_factory=list, max_length=100)


class CreateGoalProposal(StrictModel):
    message: str = Field(min_length=1, max_length=8000)
    inputs: GoalInputs
    expected_revision: Revision
    mock_scenario_id: str = Field(default="", max_length=64)


class ReplaceProposal(StrictModel):
    options: list[PlanEdit] = Field(min_length=1, max_length=1)
    expected_revision: Revision


class ConfirmProposal(StrictModel):
    option_id: str = Field(min_length=1, max_length=64)
    payload_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_revision: Revision


class StartSession(StrictModel):
    launch_token: str = Field(min_length=32, max_length=256)


class TaskStatus(StrictModel):
    status: Literal["done", "todo"]
    expected_revision: Revision


class GoalStatus(StrictModel):
    status: Literal["completed", "active"]
    expected_revision: Revision


class GoalLifecycle(StrictModel):
    expected_revision: Revision
