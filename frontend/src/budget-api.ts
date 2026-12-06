export interface BudgetCalculation {
  local_date: string; available_minutes: number | null;
  state: 'known' | 'rest' | 'coverage_unknown' | 'needs_profile' | 'needs_windows';
  unknown_sources: string[]; windows: { start: number; end: number }[]; gaps: { start: number; end: number }[];
  usable_minutes: number | null; fragmented_minutes: number | null; busy_minutes: number | null;
  limit_minutes: number | null; weekly_limit_minutes: number | null; buffer_minutes: number | null;
  minimum_block: number | null; light_applied: boolean
}
export interface BudgetTaskDifference {
  task_id: string; goal_id: string; title: string; goal_title: string; status: string;
  before_date: string; after_date: string; before_minutes: number; after_minutes: number;
  locked: boolean; start_minute: number | null; end_minute: number | null; clock_conflict: boolean
}
export interface BudgetAssessment {
  planned_minutes: number; timing_state: BudgetCalculation['state']; deficit_minutes: number | null;
  clock_conflicts: number; tasks: BudgetTaskDifference[]
}
export interface SavedBudget {
  local_date: string; available_minutes: number; timezone: string;
  budget_mode: 'manual_net' | 'derived_windows'; calculation: BudgetCalculation | null;
  freshness: 'current' | 'settings_changed' | null; assessment: BudgetAssessment
}
export interface BudgetDay extends BudgetCalculation, BudgetAssessment { previous_minutes: number | null; effective_minutes: number | null }
export interface BudgetProposal {
  id: string; kind: 'time_budget'; state: string; base_revision: number; expires_at: string;
  options: { option_id: string; payload_digest: string;
    changes: { from_date: string; until_date: string; settings_digest: string; impact_digest: string; calculations: BudgetCalculation[];
      availability_days: { local_date: string; available_minutes: number }[] };
    impact: { days: BudgetDay[]; adoptable_days: number; changed_days: number; unknown_days: number;
      unresolved_days: string[]; plans_changed: false }; assumptions: string[] }[]
}
export const budgetStateLabel = (state: BudgetCalculation['state']) => ({ known: '已核对时间', rest: '已设为休息日', coverage_unknown: '课表覆盖待补充', needs_profile: '投入偏好待确认', needs_windows: '投入窗口待补充' }[state])
