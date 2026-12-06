import type { AdjustmentAllocation, AdjustmentDay, AdjustmentDifference, AdjustmentIssue } from './adjustment-api'
import { adjustmentIssueLabel } from './adjustment-api'

// F03 恢复安排：只描述界面需要的形状，请求由父组件发起，本文件不复制请求基础设施。

export interface RecoveryDiagnosisScope {
  goal_ids: string[]
  diagnose_from: string
  diagnose_until: string
  from_date: string
  until_date: string
}

export interface RecoveryScope extends RecoveryDiagnosisScope {
  recover_task_ids: string[]
}

export interface RecoveryFact {
  record_id: string; fact_id: string; goal_id: string; goal_title: string
  task_id: string | null; task_title: string | null; occurred_on: string
  statement: string; statement_truncated: boolean; duration_minutes: number | null
  task_status: string
}

export interface RecoveryPastTask {
  goal_id: string; goal_title: string; task_id: string; title: string
  status: string; minutes: number; before: AdjustmentAllocation[]
  eligible: boolean; reason: string | null
}

export interface RecoveryDiagnosis {
  revision: number; scope: RecoveryDiagnosisScope; diagnosis_digest: string
  facts: RecoveryFact[]; facts_count: number; facts_truncated: boolean
  undated_facts: number; missing_dates: string[]; past_tasks: RecoveryPastTask[]
  notes: string[]
}

export interface RecoveryPlanUpdate { goal_id: string; base_plan_id: string; snapshot: unknown }

export interface RecoveryOptionChanges extends RecoveryScope {
  strategy: 'earliest' | 'spread'; clock_as_of: string; input_digest: string; plans: RecoveryPlanUpdate[]
}

export interface RecoveryOptionImpact {
  tasks: AdjustmentDifference[]; days: AdjustmentDay[]; issues: AdjustmentIssue[]
  diagnosis: RecoveryDiagnosis
  changed_goals: number; changed_tasks: number; preserved_tasks: number
  total_minutes: number; complete: boolean; budgets_changed: false
}

export interface RecoveryOption {
  option_id: string; payload_digest: string; title: string; description: string
  assumptions: string[]; changes: RecoveryOptionChanges; impact: RecoveryOptionImpact
}

export interface RecoveryProposal {
  id: string; kind: 'plan_recovery'; state: string; base_revision: number
  expires_at: string; options: RecoveryOption[]; missing_fields: string[]
}

export const RECOVERY_PAGE_SIZE = 7

export const strategyLabel = (value: string) =>
  value === 'earliest' ? '尽早恢复' : value === 'spread' ? '分散投入' : value

// 复用既有调整码文案，补充本批新增的钟点 / 依赖 / 空档诊断。
// 这些诊断出现在「未找到完整方案」的选项上，全部原安排保持，因此文案只陈述
// 未能核对 / 未能找到的事实，不宣称已经改到别的日期或已生效。
const recoveryOnlyLabels: Record<string, string> = {
  timing_unknown: '这一天的时间来源尚未覆盖，无法核对具体钟点；尝试其他日期后仍未找到完整安排。',
  reserved_clock_unknown: '有保留任务还没有确定钟点，无法判断当天空档；尝试其他日期后仍未找到完整安排。',
  clock_dependency_conflict: '依赖任务之间的先后与钟点无法同时满足，没有找到完整安排。',
  block_unavailable: '没有找到满足全部条件的连续时间块，保留原安排。',
  clock_in_past: '开始时段已经过去，请重新预览；原安排保持。',
}
export const recoveryIssueLabel = (issue: AdjustmentIssue) =>
  recoveryOnlyLabels[issue.code] ?? adjustmentIssueLabel(issue)

export const statusLabel = (value: string) =>
  ({ todo: '待完成', in_progress: '进行中', done: '已完成', dropped: '已移除' } as Record<string, string>)[value] ?? value

export const factStatusLabel = (value: string) =>
  ({ keep: '保持任务状态', in_progress: '进行中', done: '已完成' } as Record<string, string>)[value] ?? value

export const durationLabel = (value: number | null) =>
  value === null ? '未记录用时' : value === 0 ? '明确零分钟' : `${value} 分钟`
