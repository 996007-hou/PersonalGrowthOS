"""Independent milestone standards, confirmed evidence and explicit review decisions."""

from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from backend.app.models import LocalDate, Revision, StrictModel, Title


class MilestoneDefinition(StrictModel):
    title: Title
    expected_outcome: str = Field(min_length=1, max_length=4000)
    acceptance_criteria: str = Field(min_length=1, max_length=4000)
    due_on: LocalDate | None = None


class MilestoneEvidence(StrictModel):
    fact_id: UUID
    achievement: str = Field(min_length=1, max_length=2000)
    unfinished: str = Field(default="", max_length=2000)


class MilestoneEvidenceSet(StrictModel):
    evidence: list[MilestoneEvidence] = Field(max_length=50)

    @model_validator(mode="after")
    def unique_facts(self):
        if len({item.fact_id for item in self.evidence}) != len(self.evidence):
            raise ValueError("Choose each fact once")
        return self


class MilestoneDecision(StrictModel):
    decision: Literal["accepted", "reopened"]
    note: str = Field(min_length=1, max_length=2000)
    criteria_met: StrictBool = False

    @model_validator(mode="after")
    def explicit_review(self):
        if self.criteria_met != (self.decision == "accepted"):
            raise ValueError("Acceptance requires explicitly reviewed criteria")
        return self


class MilestoneProposalBase(StrictModel):
    expected_revision: Revision
    replaces_proposal_id: UUID | None = None


class CreateMilestoneProposal(MilestoneProposalBase):
    milestone_id: UUID | None = None
    definition: MilestoneDefinition


class CreateEvidenceProposal(MilestoneProposalBase, MilestoneEvidenceSet):
    pass


class CreateReviewProposal(MilestoneProposalBase, MilestoneDecision):
    pass
