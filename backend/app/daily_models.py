"""Inputs and immutable changes for converting an existing task to daily practice."""

from uuid import UUID

from pydantic import Field, model_validator

from backend.app.models import Allocation, LocalDate, Minutes, PlanEdit, Revision, StrictModel


class PreferredSlot(StrictModel):
    local_date: LocalDate
    start_minute: int = Field(strict=True, ge=0, lt=1440)


class CreateDailyProposal(StrictModel):
    from_date: LocalDate
    until_date: LocalDate
    practice_minutes: int = Field(strict=True, ge=1, le=1440)
    preferred_slots: list[PreferredSlot] = Field(default_factory=list, max_length=100)
    expected_revision: Revision
    replaces_proposal_id: UUID | None = None

    @model_validator(mode="after")
    def valid_range(self):
        if not 0 <= (self.until_date - self.from_date).days < 100:
            raise ValueError("Daily practice must contain 1–100 days")
        dates = [slot.local_date for slot in self.preferred_slots]
        if len(set(dates)) != len(dates) or any(
            not self.from_date <= day <= self.until_date for day in dates
        ):
            raise ValueError("Preferred slots must be unique dates within the practice range")
        return self


class DailyAllocation(Allocation):
    start_minute: Minutes | None = None
    end_minute: Minutes | None = None

    @model_validator(mode="after")
    def valid_clock(self):
        if (self.start_minute is None) != (self.end_minute is None):
            raise ValueError("Both clock values must be set or unknown")
        if self.start_minute is not None and (
            self.end_minute - self.start_minute != self.planned_minutes
        ):
            raise ValueError("Clock duration must equal planned minutes")
        return self


class DailyChanges(PlanEdit):
    goal_id: UUID
    parent_plan_id: UUID
    replaced_task_id: UUID
    allocations: list[DailyAllocation] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def daily_tasks(self):
        if any(
            task.task_type != "daily_practice" or task.due_on is None or task.depends_on
            for task in self.tasks
        ):
            raise ValueError("Replacement tasks must be independent daily practice")
        return self
