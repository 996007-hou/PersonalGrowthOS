import type { CapacityDay, GoalSummary } from './api'
import type { AdjustmentAllocation, AdjustmentDay, AdjustmentDifference, AdjustmentIssue } from './adjustment-api'
import { recoveryIssueLabel } from './recovery-api'

// D06–D08 计划历史与安全补偿：只描述界面需要的形状。请求由父组件发起，本文件不复制请求基础设施。

export interface HistoryVersionRef {
  goal_id: string; goal_title: string; before_version: number | null; after_version: number
}

export interface HistorySummary {
  action_id: string; kind: string; label: string; reason: string | null
  created_at: string; revision_before: number; revision_after: number
  scope_goal_ids: string[]; changed_tasks: number
  versions: HistoryVersionRef[]
  supports_compensation: boolean
  compensation_status: 'none' | 'undone' | 'recovered'
}

export interface HistoryList {
  goal_id: string; goal_title: string; goal_status: string
  items: HistorySummary[]; total: number; offset: number; limit: number; revision: number
}

export interface HistoryTaskDefinition {
  id: string; title: string; task_type: string; estimated_minutes: number
  estimate_source: string; priority: number; due_on: string | null; depends_on: string[]
}

export interface HistoryPlanSnapshot {
  goal: GoalSummary & { description: string; success_criteria: string }
  tasks: HistoryTaskDefinition[]
  allocations: AdjustmentAllocation[]
  availability_days: CapacityDay[]
}

export interface HistoryVersion {
  id: string; version: number; parent_version_id: string | null; reason: string; created_at: string
  snapshot: HistoryPlanSnapshot
}

export interface HistoryTask {
  goal_id: string; goal_title: string; task_id: string; title: string; status: string
  current: AdjustmentAllocation[]; historical_before: AdjustmentAllocation[]; historical_after: AdjustmentAllocation[]
  eligible: boolean; reason: string | null
}

export interface HistorySource {
  record_id: string; fact_id: string | null; statement: string | null; occurred_on: string | null
  current_valid: boolean; superseded: boolean
}

export interface HistoryBlocker {
  code: string; message: string; action_id?: string; local_date?: string; task_id?: string
}

export interface HistoryVersionPair { goal_id: string; goal_title: string; before: HistoryVersion | null; after: HistoryVersion }

export interface HistoryDetail {
  goal_id: string; goal_status: string; action: HistorySummary; revision: number; basis_digest: string
  undo_ready: boolean; recover_allowed: boolean
  versions: HistoryVersionPair[]
  tasks: HistoryTask[]
  sources: HistorySource[]; sources_count: number; sources_truncated: boolean
  blockers: HistoryBlocker[]; blockers_count: number; blockers_truncated: boolean
}

export type CompensationMode = 'undo' | 'recover'
export type CompensationStrategy = 'exact_undo' | 'restore_remaining' | 'replan_remaining'

// 提交给父级的 scope：不含 expected_revision / basis_digest，由父级按重新读取的当前详情补充。
export interface CompensationScope {
  mode: CompensationMode
  from_date?: string | null
  until_date?: string | null
  recover_task_ids?: string[]
}

export interface CompensationChanges {
  original_action_id: string; focus_goal_id: string; mode: CompensationMode; strategy: CompensationStrategy
  basis_digest: string; clock_as_of: string
  from_date: string | null; until_date: string | null; recover_task_ids: string[]
  plans: { goal_id: string; base_plan_id: string; snapshot: unknown }[]
}

export interface CompensationImpact {
  tasks: AdjustmentDifference[]; days: AdjustmentDay[]; issues: AdjustmentIssue[]
  blockers: HistoryBlocker[]
  changed_goals: number; changed_tasks: number; preserved_tasks: number; total_minutes: number
  complete: boolean; budgets_changed: false
}

export interface CompensationOption {
  option_id: string; payload_digest: string; title: string; description: string
  assumptions: string[]; changes: CompensationChanges; impact: CompensationImpact
}

export interface HistoryProposal {
  id: string; kind: 'plan_compensation'; state: string; base_revision: number
  expires_at: string; options: CompensationOption[]; missing_fields: string[]
}

export const HISTORY_PAGE_SIZE = 7

export const strategyLabel = (value: string) =>
  value === 'exact_undo' ? '精确撤销' : value === 'restore_remaining' ? '恢复剩余安排' : value === 'replan_remaining' ? '按当前情况恢复' : value

export const compensationStatusLabel = (value: string) =>
  ({ none: '未补偿', undone: '已撤销', recovered: '已恢复' } as Record<string, string>)[value] ?? value

// 复用恢复 / 调整的既有诊断文案，补充本批新增的选择、历史定义与后续冲突类码。
// 只渲染这些中文说明，界面不直接暴露内部码。
const historyOnlyLabels: Record<string, string> = {
  selection_missing: '还没有选择要恢复的任务，请勾选后重新预览。',
  selection_protected: '所选任务当前已不可移动，保持原安排。',
  future_scope: '恢复范围或未来日期不完整，请核对后重新预览。',
  history_definition_changed: '这项任务的定义或工作量已经变化，不能按历史安排恢复。',
  history_conflict: '这次操作之后已有后续变化，不能精确还原原安排；请改用按当前情况恢复。',
  unsupported: '这次操作不支持自动撤销，历史仍可查看。',
  already_compensated: '这次操作已经补偿过，不能重复撤销或恢复。',
  goal_readonly: '目标已删除或已完成，历史只读。',
  scope_readonly: '所选范围只读，不能生成补偿。',
  plan_changed: '当前计划已被其他操作改变，需要按当前情况重新核对。',
  later_action: '这次操作之后还有别的已生效操作，不能直接撤销。',
}
export const historyIssueLabel = (issue: AdjustmentIssue) =>
  historyOnlyLabels[issue.code] ?? recoveryIssueLabel(issue)
