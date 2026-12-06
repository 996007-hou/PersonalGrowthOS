import type { ClockAllocation } from './api'

export interface AdjustmentAllocation extends ClockAllocation {
  task_id: string; local_date: string; planned_minutes: number; order: number; locked: boolean
}
export interface AdjustmentDifference {
  goal_id: string; goal_title: string; task_id: string; title: string; status: string;
  reason: string | null; before: AdjustmentAllocation[]; after: AdjustmentAllocation[]; minutes: number; changed: boolean
}
export interface AdjustmentDay {
  local_date: string; confirmed_minutes: number | null; usable_minutes: number | null;
  state: string; timing_state: string; planned_minutes: number; deficit_minutes: number | null
}
export interface AdjustmentIssue {
  code: string; local_date?: string; task_id?: string; title?: string; unplaced_minutes?: number; deficit_minutes?: number
}
export interface AdjustmentScope { from_date: string; until_date: string; goal_ids: string[] }
export interface AdjustmentProposal {
  id: string; kind: 'plan_adjustment'; state: string; base_revision: number;
  options: { option_id: string; payload_digest: string; changes: AdjustmentScope;
    impact: { tasks: AdjustmentDifference[]; days: AdjustmentDay[]; issues: AdjustmentIssue[]; changed_goals: number;
      changed_tasks: number; preserved_tasks: number; total_minutes: number; complete: boolean; budgets_changed: false };
    assumptions: string[] }[]
}
export const adjustmentIssueLabel = (issue: AdjustmentIssue) => ({
  task_unplaced: `还有 ${issue.unplaced_minutes ?? 0} 分钟未找到完整安排，请核对时间、期限和目标范围。`,
  capacity_conflict: `任务占用仍超出 ${issue.deficit_minutes ?? 0} 分钟，保持原安排。`,
  budget_missing: '这一天尚无已确认预算，请先核对日期预算。',
  budget_stale: '时间设置已变化，请先重新预览并确认这一天的预算。',
  order_conflict: '当天执行顺序有冲突，需要重新核对。',
  deadline_conflict: '原安排与任务期限或每日指定日期冲突，需要核对。',
  clock_conflict: '保留任务的钟点与已保存窗口或日程冲突，请核对锁定及每日任务。',
  clock_overlap: '保留任务的钟点彼此重叠，请核对相关安排。',
  dependency_conflict: '原安排与任务依赖顺序冲突，需要核对。',
  dependency_unresolved: '未找到满足任务依赖的完整方案，请核对依赖与保留任务。',
}[issue.code] ?? '未找到完整方案，请核对相关条件。')
