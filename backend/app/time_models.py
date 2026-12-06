"""Validated time-source drafts. Saved settings do not replace net availability."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.app.models import LocalDate, Minutes, Revision, StrictModel, Title

DayIndex = Annotated[int, Field(strict=True, ge=0, le=6)]


def bounded_range(start, end):
    if not 0 <= (end - start).days < 366:
        raise ValueError("Date range must contain 1–366 days")


class TimeWindow(StrictModel):
    start: Minutes
    end: Minutes

    @model_validator(mode="after")
    def valid_window(self):
        if self.end <= self.start:
            raise ValueError("A daily window must end after it starts")
        return self


class TimeProfile(StrictModel):
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    from_date: LocalDate
    until_date: LocalDate
    limits: list[Minutes] = Field(min_length=7, max_length=7)
    windows: list[list[TimeWindow]] = Field(min_length=7, max_length=7)
    light_enabled: bool = Field(strict=True)
    light_limit: Minutes
    busy_threshold: int = Field(strict=True, ge=1, le=1440)
    buffer_minutes: int = Field(strict=True, ge=0, le=120)
    minimum_block: int = Field(strict=True, ge=1, le=1440)

    @model_validator(mode="after")
    def valid_profile(self):
        bounded_range(self.from_date, self.until_date)
        if any(len(windows) > 4 for windows in self.windows):
            raise ValueError("At most four windows per day")
        return self


class TimeRule(StrictModel):
    rule_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    title: Title
    days: list[DayIndex] = Field(min_length=1, max_length=7)
    start: int = Field(strict=True, ge=0, le=1439)
    end: Minutes
    from_date: LocalDate
    until_date: LocalDate
    interval: int = Field(strict=True, ge=1, le=2)
    active: bool = Field(default=True, strict=True)
    excluded_dates: list[LocalDate] = Field(default_factory=list, max_length=366)
    teacher: str = Field(default="", max_length=160)
    location: str = Field(default="", max_length=500)
    week_label: str = Field(default="", max_length=80)
    periods: list[Annotated[int, Field(strict=True, ge=1, le=20)]] = Field(
        default_factory=list, max_length=20
    )
    review_notes: list[Annotated[str, Field(max_length=500)]] = Field(
        default_factory=list, max_length=10
    )

    @model_validator(mode="after")
    def valid_rule(self):
        bounded_range(self.from_date, self.until_date)
        if self.start == self.end or len(set(self.days)) != len(self.days):
            raise ValueError("Invalid time or duplicate weekday")
        if any(not self.from_date <= day <= self.until_date for day in self.excluded_dates):
            raise ValueError("Excluded date outside rule range")
        return self


class TimeSource(StrictModel):
    source_id: UUID | None = None
    origin_key: str | None = Field(default=None, min_length=1, max_length=160)
    name: Title
    kind: Literal["course", "work", "rest"]
    enabled: bool = Field(strict=True)
    from_date: LocalDate
    until_date: LocalDate
    requires_coverage: bool = Field(strict=True)
    origin: str = Field(default="手动录入", max_length=500)
    notes: list[Annotated[str, Field(max_length=1000)]] = Field(default_factory=list, max_length=10)
    rules: list[TimeRule] = Field(max_length=500)
    calendar: "ImportedCalendar | None" = None

    @model_validator(mode="after")
    def valid_source(self):
        bounded_range(self.from_date, self.until_date)
        if not self.rules and self.calendar is None:
            raise ValueError("A manual source needs at least one rule")
        if len({rule.rule_key for rule in self.rules}) != len(self.rules):
            raise ValueError("Duplicate rule keys")
        if any(
            rule.from_date < self.from_date or rule.until_date > self.until_date
            for rule in self.rules
        ):
            raise ValueError("Rule outside declared source coverage")
        return self


class ImportedEvent(StrictModel):
    instance_key: str = Field(pattern=r"^[a-f0-9]{64}$")
    uid: str = Field(min_length=1, max_length=512)
    recurrence_id: str = Field(max_length=80)
    local_date: LocalDate
    title: Title
    start: int = Field(strict=True, ge=0, le=1439)
    end: Minutes
    all_day: bool = Field(strict=True)
    transparent: bool = Field(strict=True)
    location: str = Field(max_length=500)


class CoverageRange(StrictModel):
    from_date: LocalDate
    until_date: LocalDate


class ImportedCalendar(StrictModel):
    events: list[ImportedEvent] = Field(max_length=5000)
    coverage_ranges: list[CoverageRange] = Field(max_length=366)
    content_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    floating_timezone: Literal["Asia/Shanghai", "UTC"] | None = None


TimeSource.model_rebuild()


class TimeDraft(StrictModel):
    profile: TimeProfile | None = None
    sources: list[TimeSource] = Field(max_length=20)

    @model_validator(mode="after")
    def unique_sources(self):
        for values in (
            [source.source_id for source in self.sources if source.source_id],
            [source.origin_key for source in self.sources if source.origin_key],
        ):
            if len(set(values)) != len(values):
                raise ValueError("Duplicate sources")
        return self


class CreateTimeProposal(TimeDraft):
    expected_revision: Revision
