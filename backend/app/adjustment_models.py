"""Explicit goal and date scope for existing-plan adjustments."""

from uuid import UUID

from pydantic import Field, model_validator

from backend.app.budget_models import BudgetRange
from backend.app.models import Revision


class AdjustmentScope(BudgetRange):
    goal_ids: list[UUID] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_goals(self):
        if len(self.goal_ids) != len(set(self.goal_ids)):
            raise ValueError("目标不能重复")
        return self


class CreateAdjustmentProposal(AdjustmentScope):
    expected_revision: Revision
    replaces_proposal_id: UUID | None = None
