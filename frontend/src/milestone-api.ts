import type { GoalSummary, Proposal } from './api'

export interface MilestoneDefinition {
  title: string; expected_outcome: string; acceptance_criteria: string; due_on: string | null
}
export interface EvidenceInput { fact_id: string; achievement: string; unfinished: string }
export interface EvidenceSource {
  fact_id: string; record_id: string; goal_id: string; task_id: string | null
  statement: string; occurred_on: string | null; duration_minutes: number | null
  source_valid: boolean; superseded_by_id: string | null; source_digest: string; fact_digest: string
}
export type MilestoneEvidence = EvidenceSource & EvidenceInput
export interface MilestoneSnapshot { definition: MilestoneDefinition; evidence: MilestoneEvidence[] }
export interface MilestoneReview {
  id: string; decision: 'accepted' | 'reopened'; note: string; created_at: string
  snapshot: MilestoneSnapshot; action_id: string
}
export interface Milestone extends MilestoneDefinition {
  id: string; goal_id: string; status: 'open' | 'accepted'; goal_status: GoalSummary['status']
  evidence: MilestoneEvidence[]; latest_review: MilestoneReview | null
  needs_review: boolean; review_reasons: string[]
}
export interface MilestoneOption {
  option_id: string; payload_digest: string
  changes: {
    operation: 'definition' | 'evidence' | 'review'; goal_id: string; milestone_id: string | null
    input: MilestoneDefinition | { evidence: EvidenceInput[] } | { decision: string; note: string; criteria_met: boolean }
    snapshot: MilestoneSnapshot
  }
  impact: { before: MilestoneSnapshot | null; after: MilestoneSnapshot }
}
export interface MilestoneProposal extends Omit<Proposal, 'kind' | 'options'> {
  kind: 'milestone_change'; options: MilestoneOption[]
}
export interface MilestoneList { items: Milestone[]; total: number; proposal: MilestoneProposal | null; revision: number }
export interface MilestoneDetail {
  milestone: Milestone; reviews: MilestoneReview[]; reviews_total: number
  proposal: MilestoneProposal | null; revision: number
}
