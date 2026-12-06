/**
 * 人工修改优先的字段合并（纯函数，可独立验证）。
 *
 * 契约（PGO-TRIAL-C-20261022 子项3）：
 * - 输入：识别结果、当前字段值、人工修改标记；输出：安全补充 patch（只补充/刷新自动字段）。
 * - 人工改过的标题、成功标准、任务、时长、日期绝不被再次识别覆盖。
 * - 识别结果缺少来源凭据（basis）或与当前描述/today 不一致即视为过期，一律不回灌。
 * - 未识别（null/空）不清除已有值、不写 0；识别值与当前值相同则不进 patch。
 * - 不含任何 I/O、不读系统日期、不调用模型；App 接线由根按 projects/tasks 下接线说明完成。
 */
import type { RecognitionBasis, RecognizedGoal, RecognizedTask } from './goal-recognition.ts'

export type { RecognitionBasis, RecognizedGoal, RecognizedTask }

export interface GoalFormFields {
  title?: string | null
  successCriteria?: string | null
  tasks?: RecognizedTask[] | null
  startOn?: string | null
  deadline?: string | null
}

export interface GoalManualFlags {
  /** 标题手动修改。 */
  title?: boolean
  /** 成功标准手动修改。 */
  successCriteria?: boolean
  /** 任务列表手动修改（含增删调序）。 */
  tasks?: boolean
  /** 任务估时/时长手动修改（保护 tasks.patch 不覆盖分钟）。 */
  minutes?: boolean
  /** 日期整体手动修改（等价 startOn+deadline）。 */
  dates?: boolean
  startOn?: boolean
  deadline?: boolean
}

export interface GoalMergePatch {
  title?: string
  successCriteria?: string
  tasks?: RecognizedTask[]
  startOn?: string
  deadline?: string
}

export interface GoalMergeResult {
  /** 安全补充 patch：可直接赋给表单的字段子集。 */
  patch: GoalMergePatch
  /** 实际进入 patch 的字段名。 */
  applied: string[]
  /** 因人工修改标记而保留（未覆盖）的字段名。 */
  preserved: string[]
  /** true 表示识别结果过期/来源不明，已整体拒绝回灌。 */
  stale: boolean
  /** 可直接展示的提示（含识别 notes）。 */
  notes: string[]
}

/** 源绑定只做首尾空白裁剪后的精确比较；内部空白/换行差异即视为内容变化，旧识别不得混绑新描述。 */
function normalizeMessage(text: string): string {
  return text.trim()
}

function sameTasks(a: RecognizedTask[] | null | undefined, b: RecognizedTask[] | null | undefined): boolean {
  return JSON.stringify(a ?? []) === JSON.stringify(b ?? [])
}

export function mergeRecognizedGoal(input: {
  recognized: RecognizedGoal | null
  /** 表单当前的描述与 today（调用方按应用时区提供）。 */
  current: RecognitionBasis
  fields?: GoalFormFields
  manual?: GoalManualFlags
}): GoalMergeResult {
  const { recognized, current, fields = {}, manual = {} } = input
  if (!recognized) return { patch: {}, applied: [], preserved: [], stale: false, notes: [] }

  const basis = recognized.basis
  const stale = !basis
    || normalizeMessage(basis.message) !== normalizeMessage(current.message)
    || basis.today !== current.today
  if (stale) {
    return {
      patch: {},
      applied: [],
      preserved: [],
      stale: true,
      notes: ['识别结果已过期或来源不明，未写回表单；请重新识别。', ...recognized.notes],
    }
  }

  const preservedSet = new Set<string>()
  if (manual.title) preservedSet.add('title')
  if (manual.successCriteria) preservedSet.add('successCriteria')
  if (manual.tasks) preservedSet.add('tasks')
  if (manual.minutes) preservedSet.add('minutes')
  if (manual.dates) {
    preservedSet.add('dates')
    preservedSet.add('startOn')
    preservedSet.add('deadline')
  }
  if (manual.startOn) preservedSet.add('startOn')
  if (manual.deadline) preservedSet.add('deadline')

  const patch: GoalMergePatch = {}
  const applied: string[] = []
  const keepTitle = manual.title === true
  const keepCriteria = manual.successCriteria === true
  const keepTasks = manual.tasks === true || manual.minutes === true
  const keepStart = manual.dates === true || manual.startOn === true
  const keepDeadline = manual.dates === true || manual.deadline === true

  const title = recognized.title.trim()
  if (!keepTitle && title && title !== (fields.title ?? '')) {
    patch.title = recognized.title
    applied.push('title')
  }
  const criteria = recognized.successCriteria.trim()
  if (!keepCriteria && criteria && criteria !== (fields.successCriteria ?? '')) {
    patch.successCriteria = recognized.successCriteria
    applied.push('successCriteria')
  }
  if (!keepTasks && recognized.tasks.length && !sameTasks(fields.tasks, recognized.tasks)) {
    patch.tasks = recognized.tasks
    applied.push('tasks')
  }
  if (!keepStart && recognized.startOn && recognized.startOn !== (fields.startOn ?? '')) {
    patch.startOn = recognized.startOn
    applied.push('startOn')
  }
  if (!keepDeadline && recognized.deadline && recognized.deadline !== (fields.deadline ?? '')) {
    patch.deadline = recognized.deadline
    applied.push('deadline')
  }

  const notes: string[] = []
  if (preservedSet.size) notes.push('已保留手动修改字段：' + [...preservedSet].join('、') + '。')
  notes.push(...recognized.notes)
  return { patch, applied, preserved: [...preservedSet], stale: false, notes: [...new Set(notes)] }
}
