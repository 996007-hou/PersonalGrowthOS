import type { ApiError } from './api'
import type { MemoryKind, MemoryScope, MemorySource } from './memory-api'

// F04/F05 当前事项上下文：严格按合同 projects/Project02-memory-context.md §3–§7 定义 DTO。
// 组件自管请求、分页与代次（§7），本文件只放类型与文案，不复制请求基础设施。

export type { MemoryKind, MemoryScope, MemorySource }

export interface ContextScope {
  goal_id: string
  goal_title: string
  task_id: string | null
  task_title: string | null
  task_status: 'todo' | 'in_progress' | 'done' | null
}

/** 同一规整语境下存在不同修正文本时给出的歧义组信息（R1 §5）。 */
export interface ContextAmbiguity {
  group_id: string
  member_count: number
  distinct_correction_count: number
  ambiguity_digest: string
}

export interface ContextCandidate {
  memory_id: string
  version: number
  basis_digest: string
  kind: MemoryKind
  scope: MemoryScope
  goal_id: string | null
  content: string | null
  context: string | null
  original_misunderstanding: string | null
  source: MemorySource | null
  match_reason: { code: string; detail: string }
  ambiguity: ContextAmbiguity | null
}

export interface ContextPreview {
  request_id: string
  request_digest: string
  revision: number
  scope: ContextScope
  items: ContextCandidate[]
  eligible_total: number
  offset: number
  limit: number
  next_offset: number | null
}

/** verify 请求里的单条选择（R1 §6：非法重复 ID 是 422 格式错误）。 */
export interface ContextSelection {
  memory_id: string
  version: number
  basis_digest: string
  ambiguity_digest: string | null
}

/** 同轮跨页保留的无正文选择快照（§142：来源字段用于守卫检查与同组互斥）。 */
export interface ContextIntentSnapshot {
  memory_id: string
  version: number
  basis_digest: string
  ambiguity_group_id: string | null
  ambiguity_digest: string | null
  source_record_id: string | null
  source_fact_id: string | null
  source_digest: string | null
  request_id: string
  request_digest: string
  revision: number
}

export interface ContextVerify {
  request_id: string
  request_digest: string
  revision: number
  ok: boolean
  selected: ContextCandidate[]
  failures: { memory_id: string | null; reason_code: string }[]
}

export const CONTEXT_EXPRESSION_MAX = 500
/** 所有正文每页合计与最终人工核对都最多 5 条（R1 §5）。 */
export const CONTEXT_PAGE_MAX = 5
export const CONTEXT_SELECTED_MAX = 5

export const matchReasonText = (code: string) =>
  (
    {
      context_equal: '触发语境与当前表达一致',
      context_contained: '当前表达包含触发语境',
      goal_eligible_only: '本目标范围，资格通过，相关性由你判断',
      global_eligible_only: '全局范围，资格通过，相关性由你判断',
    } as Record<string, string>
  )[code] ?? code

const failureLabels: Record<string, string> = {
  request_changed: '请求已变化，请重新读取候选后再核对。',
  scope_changed: '当前目标或事项已变化，请重新读取候选。',
  revision_changed: '材料已变化，请重新读取候选。',
  not_found: '所选记忆已不存在。',
  deleted: '所选记忆已删除。',
  needs_review: '所选记忆的来源已变化，需复核后才能使用。',
  disabled: '所选纠错已停用。',
  version_changed: '所选记忆已有新版本，请重新核对。',
  basis_changed: '所选记忆内容已变化，请重新读取并核对。',
  correction_incomplete: '所选纠错信息不完整，补全原误解后才能使用。',
  no_longer_eligible: '所选记忆已不符合当前范围，请重新读取。',
  no_longer_matched: '所选纠错与当前表达不再匹配。',
  ambiguity_changed: '歧义分组已变化，请重新读取并核对。',
  ambiguity_multiple_selected: '同一歧义组只能选择一条，请重新核对。',
}
export const verifyFailureText = (code: string) =>
  failureLabels[code] ?? '所选条目已无法核对，请重新读取候选。'

const errorLabels: Record<string, string> = {
  MEMORY_CONTEXT_STALE: '材料已变化，请重新读取候选。',
  MEMORY_CONTEXT_SCOPE_INVALID: '只能为进行中的目标读取候选；已放弃的事项不能作为当前事项。',
  MEMORY_SCOPE_MISMATCH: '任务不属于这个目标，请重新选择。',
  NOT_FOUND: '目标或任务不存在，请重新选择。',
}
export const contextErrorText = (cause: unknown, fallback = '读取未完成，请重试。') => {
  const error = cause as ApiError | undefined
  if (error && typeof error.code === 'string' && errorLabels[error.code]) return errorLabels[error.code]
  if (error && typeof error.code === 'string' && typeof error.message === 'string' && error.message) return error.message
  return fallback
}
