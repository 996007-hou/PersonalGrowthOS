import type { ApiError } from './api'

// F01–F03 个人记忆：严格按契约 projects/Project02-personal-memory.md 第「API」节定义 DTO。
// 组件自管请求（契约第 38 条），本文件只放类型与文案，不复制请求基础设施。

export type MemoryKind = 'stable_preference' | 'goal_background' | 'contextual_correction'
export type MemoryScope = 'global' | 'goal'
export type MemoryOperation = 'adopt' | 'update' | 'delete' | 'disable' | 'enable'
export type MemoryStoredState = 'confirmed' | 'deleted'
export type MemoryEffectiveState = 'confirmed' | 'needs_review' | 'deleted'
export type MemoryListState = MemoryEffectiveState

export const MEMORY_PAGE_SIZE = 7
export const MEMORY_CONTENT_MAX = 1000
export const MEMORY_CONTEXT_MAX = 500
export const MEMORY_MISUNDERSTANDING_MAX = 1000

/** 来源只暴露元数据，不含原文正文（正文按需走现有记录详情）。 */
export interface MemorySource {
  record_id: string
  fact_id: string | null
  goal_id: string | null
  goal_title: string | null
  task_id: string | null
  confirmed_action_id: string | null
  source_digest: string | null
  valid: boolean
  superseded_by_id: string | null
}

/** 写入用定义：content 必填；context 仅纠错类非空；原误解可省略（服务端按 null 兼容）。 */
export interface MemoryDefinition {
  kind: MemoryKind
  content: string
  scope: MemoryScope
  goal_id: string | null
  context: string | null
  original_misunderstanding?: string | null
}

/** 读取用定义：删除后 content/context/原误解为 null（redacted 版本）。 */
export interface MemoryVersionDefinition {
  kind: MemoryKind
  content: string | null
  scope: MemoryScope
  goal_id: string | null
  context: string | null
  original_misunderstanding: string | null
}

export interface MemoryCandidates {
  source: MemorySource | null
  seed: string | null
  existing_memory_id: string | null
  blocked_reason: string | null
  revision: number
}

export interface MemorySummary {
  id: string
  kind: MemoryKind
  content: string | null
  scope: MemoryScope
  goal_id: string | null
  context: string | null
  original_misunderstanding: string | null
  version: number
  state: MemoryStoredState
  disabled: boolean
  effective_state: MemoryEffectiveState
  review_reasons: string[]
  source: MemorySource | null
  created_at: string
  updated_at: string
}

export interface MemoryList {
  items: MemorySummary[]
  total: number
  counts: { confirmed: number; needs_review: number; deleted: number }
  revision: number
}

export interface MemoryVersion {
  version: number
  definition: MemoryVersionDefinition
  action_id: string
  created_at: string
  redacted: boolean
}

export interface MemoryDetail {
  memory: MemorySummary & { basis_digest: string }
  versions: MemoryVersion[]
  versions_total: number
  revision: number
}

/** POST 预览只回 proposal_id；随后单独 GET /api/proposals/{id} 取 preview。 */
export interface MemoryProposalRef { proposal_id: string; revision: number }

export interface MemoryOptionChanges {
  operation: MemoryOperation
  memory_id: string | null
  source: MemorySource | null
  basis_digest: string | null
  definition: MemoryDefinition | null
}

export interface MemoryOption {
  option_id: string
  payload_digest: string
  changes: MemoryOptionChanges
  impact: {
    before: MemoryDefinition | null
    after: MemoryDefinition | null
    clears_history: boolean
    disabled_before?: boolean | null
    disabled_after?: boolean | null
  }
  assumptions: string[]
}

export interface MemoryProposal {
  id: string
  kind: 'memory_change'
  state: string
  base_revision: number
  expires_at: string
  options: MemoryOption[]
  missing_fields: string[]
}

/** GET /api/proposals/{id} 的既有包装形状（不是 proposal 本身）。 */
export interface MemoryProposalView {
  proposal: MemoryProposal
  revision: number
}

export interface MemoryConfirmResult {
  memory_id: string
  version: number
  operation: MemoryOperation
  action_id: string
  revision: number
}

export const kindLabel = (kind: string) =>
  ({ stable_preference: '稳定偏好', goal_background: '目标背景', contextual_correction: '有语境纠错' } as Record<string, string>)[kind] ?? kind

export const scopeLabel = (scope: string) => (scope === 'global' ? '全局' : scope === 'goal' ? '仅这个目标' : scope)

export const operationLabel = (operation: string) =>
  (
    {
      adopt: '采用为记忆',
      update: '修改记忆',
      delete: '删除记忆',
      disable: '停用纠错',
      enable: '重新启用纠错',
    } as Record<string, string>
  )[operation] ?? operation

export const stateLabel = (state: string) =>
  ({ confirmed: '有效', needs_review: '需复核', deleted: '已删除' } as Record<string, string>)[state] ?? state

// contract 未固定 review_reasons / blocked_reason 的码表：含中文时直接显示（服务端已本地化），
// 否则按已知码转写，未知码给中性文案，界面不暴露内部码。
const reasonLabels: Record<string, string> = {
  source_superseded: '来源原文已被新版本替代，需复核',
  superseded: '来源原文已被新版本替代，需复核',
  fact_invalid: '来源确认事实已失效，需复核',
  action_inactive: '来源确认操作已不再生效，需复核',
  source_digest_changed: '来源内容摘要已变化，需复核',
  goal_archived: '来源目标已删除，需复核',
}
const blockedLabels: Record<string, string> = {
  not_confirmed: '这条记录还没有核对，先完成事实核对才能整理记忆。',
  fact_invalid: '来源确认事实已失效，请到新原文重新核对。',
  source_superseded: '来源原文已被新版本替代，请到新原文重新核对。',
  goal_archived: '来源目标已删除，本批不从这里整理记忆。',
  existing_memory: '这条来源已经有记忆，请到详情查看或修改。',
  source_deleted: '这条来源的记忆已删除，本批不允许重新建立。',
}
const hasChinese = (value: string) => /[\u4e00-\u9fff]/.test(value)
const localize = (value: string, table: Record<string, string>, fallback: string) =>
  hasChinese(value) ? value : table[value] ?? fallback

export const reasonText = (code: string) => localize(code, reasonLabels, '来源或材料已变化，需复核')
export const blockedText = (code: string) => localize(code, blockedLabels, '暂时不能从这条记录整理记忆。')

export const contentText = (content: string | null) => (content === null ? '（文本已清除）' : content)
export const contextText = (context: string | null) => (context === null ? '未填写语境' : context)
export const misunderstandingText = (value: string | null) =>
  value === null ? '尚未填写原误解，不参与当前事项上下文' : value

// 服务端已回中文 message；这里只为已知码提供更可行动的措辞。
const errorLabels: Record<string, string> = {
  MEMORY_SOURCE_INVALID: '来源已失效，不能继续采用或修改；可以查看或删除已有记忆。',
  MEMORY_ALREADY_EXISTS: '这条来源已经有记忆，请到详情查看或修改。',
  MEMORY_DELETED: '这条记忆已删除，不能继续修改。',
  MEMORY_SOURCE_DELETED: '这条来源的记忆已删除，本批不允许重新建立。',
  MEMORY_BASIS_CHANGED: '记忆内容已变化，请重新读取后再核对。',
  MEMORY_SCOPE_MISMATCH: '范围与来源目标不一致，请重新选择。',
  MEMORY_KIND_CHANGED: '修改保持原记忆类别；本批不支持更换已有记忆的类别。',
  MEMORY_OPERATION_NOT_APPLICABLE: '只有有语境纠错可以停用或启用。',
  MEMORY_STATE_UNCHANGED: '这条记忆的停用状态没有变化，请先重新读取。',
  MEMORY_CORRECTION_INCOMPLETE: '重新启用前请先补全这条纠错的原误解、修正与语境。',
}
export const errorText = (cause: unknown, fallback = '操作未完成，请重试。') => {
  const error = cause as ApiError | undefined
  if (error && typeof error.code === 'string' && errorLabels[error.code]) return errorLabels[error.code]
  if (error && typeof error.message === 'string' && error.message) return error.message
  return fallback
}
