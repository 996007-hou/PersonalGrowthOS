import type { Allocation, ClockAllocation, PlanEdit } from './api'

export interface DailyDraft {
  goal_id: string; from_date: string; until_date: string; practice_minutes: number;
  preferred_slots: { local_date: string; start_minute: number }[]
}
export interface DailyDayImpact {
  local_date: string; previous_budget: number | null; proposed_budget: number; reserved_minutes: number;
  start_minute: number | null; end_minute: number | null; gap_start: number | null; gap_end: number | null;
  timing_state: 'scheduled' | 'coverage_unknown'; unknown_sources: string[]
}
export interface DailyProposal {
  id: string; kind: 'daily_plan'; state: string; base_revision: number; expires_at: string;
  options: {
    option_id: string; payload_digest: string; assumptions: string[];
    changes: PlanEdit & { goal_id: string; parent_plan_id: string; replaced_task_id: string; allocations: (Allocation & ClockAllocation)[] };
    impact: { previous_days: number; previous_minutes: number; practice_days: number; practice_minutes: number; required_minutes: number; days: DailyDayImpact[] }
  }[]
}
