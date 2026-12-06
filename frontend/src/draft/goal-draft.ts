// 目标创建表单的草稿快照与恢复（U09）：描述、标题、标准、任务、频率、时长、日期。
// 只镜像表单输入与必要的请求身份；凭据类字段一律不进草稿（后端也会拒绝）。
export interface GoalDraftTaskSnapshot {
  task_key: string
  title: string
  estimated_minutes: number
  cadence: 'once' | 'daily'
  task_type: string
  estimate_source: 'mock' | 'user' | 'ai_candidate'
  priority: number
  depends_on: string[]
  due_on: string | null
}

export interface GoalDraftRequestIdentity {
  request_id: string
  path: string
  body_digest: string
  proposal_id: string | null
  body?: Record<string, unknown> | null
}

export interface GoalDraftPayload {
  message: string
  title: string
  criteria: string
  start_on: string | null
  deadline: string | null
  demo_mode: boolean
  tasks: GoalDraftTaskSnapshot[]
  capacity_days: { local_date: string; available_minutes: number }[]
  request_identity: GoalDraftRequestIdentity | null
}

export interface GoalFormState {
  message: string
  title: string
  criteria: string
  startOn: string
  deadline: string
  demoMode: boolean
  tasks: GoalDraftTaskSnapshot[]
  capacity: { local_date: string; available_minutes: number }[]
  requestIdentity: GoalDraftRequestIdentity | null
}

export function exportGoalDraft(form: GoalFormState): GoalDraftPayload {
  return {
    message: form.message.slice(0, 8000),
    title: form.title.slice(0, 160),
    criteria: form.criteria.slice(0, 2000),
    start_on: form.startOn || null,
    deadline: form.deadline || null,
    demo_mode: form.demoMode,
    tasks: form.tasks.slice(0, 100).map(task => ({
      task_key: task.task_key,
      title: task.title.slice(0, 160),
      estimated_minutes: Math.max(0, Math.floor(Number(task.estimated_minutes) || 0)),
      cadence: task.cadence === 'daily' ? 'daily' : 'once',
      task_type: task.task_type || 'practice',
      estimate_source: task.estimate_source ?? 'user',
      priority: Math.min(5, Math.max(1, Math.floor(Number(task.priority) || 1))),
      depends_on: [...(task.depends_on ?? [])],
      due_on: task.due_on ?? null,
    })),
    capacity_days: form.capacity.slice(0, 366).map(day => ({
      local_date: day.local_date,
      available_minutes: Math.min(1440, Math.max(0, Math.floor(Number(day.available_minutes) || 0))),
    })),
    request_identity: form.requestIdentity,
  }
}

export function applyGoalDraft(payload: GoalDraftPayload): GoalFormState {
  return {
    message: payload.message ?? '',
    title: payload.title ?? '',
    criteria: payload.criteria ?? '',
    startOn: payload.start_on ?? '',
    deadline: payload.deadline ?? '',
    demoMode: !!payload.demo_mode,
    tasks: (payload.tasks ?? []).map(task => ({ ...task, depends_on: [...(task.depends_on ?? [])] })),
    capacity: (payload.capacity_days ?? []).map(day => ({ ...day })),
    requestIdentity: payload.request_identity ?? null,
  }
}

/** 字段组是否与快照一致：一致说明进入 AI 后没有被人工改动，才允许旧结果回填。 */
export function goalGroupUnchanged(before: GoalDraftPayload, current: GoalDraftPayload, group: 'title' | 'criteria' | 'message' | 'tasks' | 'dates'): boolean {
  if (group === 'title') return before.title === current.title
  if (group === 'criteria') return before.criteria === current.criteria
  if (group === 'message') return before.message === current.message
  if (group === 'dates') return before.start_on === current.start_on && before.deadline === current.deadline
  return JSON.stringify(before.tasks) === JSON.stringify(current.tasks)
}
