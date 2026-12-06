import type { CapacityDay, SavedPlan, TaskDraft } from './api'

export const plusDate = (value: string, offset: number) => new Date(Date.parse(value + 'T00:00:00Z') + offset * 86400000).toISOString().slice(0, 10)
export const mondayOf = (value: string) => plusDate(value, -((new Date(value + 'T00:00:00Z').getUTCDay() + 6) % 7))
export const monthStart = (value: string) => value.slice(0, 7) + '-01'
export function datesBetween(from: string, until: string, max = 366): string[] {
  const count = (Date.parse(until + 'T00:00:00Z') - Date.parse(from + 'T00:00:00Z')) / 86400000 + 1
  if (!Number.isInteger(count) || count < 1 || count > max) return []
  return Array.from({ length: count }, (_, index) => plusDate(from, index))
}

export function expandDailyTasks(tasks: TaskDraft[], cadence: Record<string, 'once' | 'daily'>, from: string, until: string): TaskDraft[] {
  const dates = datesBetween(from, until)
  if (!dates.length) throw new Error('请填写有效的开始日期与目标期限，范围最多 366 天。')
  const result = tasks.flatMap(task => cadence[task.task_key] === 'daily'
    ? dates.map(day => ({ ...task, task_key: task.task_key + '_' + day, task_type: 'daily_practice', due_on: day, depends_on: [] }))
    : [{ ...task }])
  if (result.length > 100) throw new Error(`每天重复展开后有 ${result.length} 项任务，当前最多支持 100 项。请缩短范围或减少重复任务。`)
  return result
}

export function dailyPreview(plan: SavedPlan, plans: SavedPlan[], budgets: CapacityDay[], from: string, until: string, minutes: number) {
  const dates = datesBetween(from, until, 100)
  if (!dates.length || !Number.isInteger(minutes) || minutes < 1 || minutes > 1440) return []
  const capacities = new Map(budgets.map(day => [day.local_date, day.available_minutes]))
  const reserved = new Map<string, number>()
  for (const other of plans) {
    if (other.goal.id === plan.goal.id || !['active', 'completed'].includes(other.goal.status)) continue
    for (const item of other.current_plan.snapshot.allocations) reserved.set(item.local_date, (reserved.get(item.local_date) ?? 0) + item.planned_minutes)
  }
  return dates.map(local_date => {
    const available_minutes = capacities.get(local_date) ?? null
    const reserved_minutes = reserved.get(local_date) ?? 0
    return { local_date, required_minutes: minutes, available_minutes, reserved_minutes,
      deficit_minutes: available_minutes === null ? null : Math.max(0, minutes + reserved_minutes - available_minutes) }
  })
}
