"""User-selected range for deriving budgets from saved time settings."""

from uuid import UUID

from pydantic import model_validator

from backend.app.models import LocalDate, Revision, StrictModel
from backend.app.time_models import bounded_range


class BudgetRange(StrictModel):
    from_date: LocalDate
    until_date: LocalDate

    @model_validator(mode="after")
    def valid_range(self):
        bounded_range(self.from_date, self.until_date)
        return self


class CreateBudgetProposal(BudgetRange):
    expected_revision: Revision
    replaces_proposal_id: UUID | None = None
