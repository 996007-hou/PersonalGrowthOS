"""The file is a preview input; only explicit confirmation changes the calendar."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.app.models import LocalDate, Revision, StrictModel, Title
from backend.app.time_models import bounded_range


class ImportCalendar(StrictModel):
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(max_length=2 * 1024 * 1024)
    name: Title
    kind: Literal["course", "work", "rest"] = "course"
    source_id: UUID | None = None
    from_date: LocalDate
    until_date: LocalDate
    mode: Literal["merge", "replace"] = "merge"
    complete_coverage: bool = Field(default=False, strict=True)
    floating_timezone: Literal["Asia/Shanghai", "UTC"] | None = None

    @model_validator(mode="after")
    def valid_import(self):
        bounded_range(self.from_date, self.until_date)
        if not self.filename.lower().endswith(".ics"):
            raise ValueError("Please select an .ics file")
        if len(self.content.encode("utf-8")) > 2 * 1024 * 1024:
            raise ValueError("File exceeds 2 MB")
        if self.mode == "replace" and not self.complete_coverage:
            raise ValueError("Range replacement requires an explicit complete-coverage declaration")
        return self


class CreateCalendarImport(ImportCalendar):
    expected_revision: Revision
    replaces_proposal_id: UUID | None = None
