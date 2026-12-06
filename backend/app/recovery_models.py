"""Explicit observation, future scope, and opt-in past tasks for recovery."""

from uuid import UUID

from pydantic import Field, field_validator, model_validator

from backend.app.budget_models import BudgetRange
from backend.app.models import LocalDate, Revision
from backend.app.time_models import bounded_range


class RecoveryDiagnosisScope(BudgetRange):
    goal_ids: list[UUID] = Field(min_length=1, max_length=20)
    diagnose_from: LocalDate
    diagnose_until: LocalDate

    @field_validator("goal_ids")
    @classmethod
    def distinct_goals(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("Choose each goal once")
        return value

    @model_validator(mode="after")
    def observation_range(self):
        bounded_range(self.diagnose_from, self.diagnose_until)
        if self.diagnose_until > self.from_date:
            raise ValueError("Observation must end before the future range")
        return self


class DiagnoseRecovery(RecoveryDiagnosisScope):
    expected_revision: Revision


class RecoveryScope(RecoveryDiagnosisScope):
    recover_task_ids: list[UUID] = Field(default_factory=list, max_length=500)

    @field_validator("recover_task_ids")
    @classmethod
    def distinct_tasks(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("Choose each past task once")
        return value


class CreateRecoveryProposal(RecoveryScope):
    diagnosis_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_revision: Revision
    replaces_proposal_id: UUID | None = None
