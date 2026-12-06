/* 每周净时间模板的纯逻辑（无Vue依赖）：
   - weekly 模板每工作日可以是“尚未设置”（null）或明确分钟（0 = 当天不安排）；
   - 已确认日期预算（confirmed）永远优先于模板与例外，旧预算不被模板覆盖；
   - 展开只外发已知值（合法整数分钟），未知日期不冒充 0/60/90。 */

export interface WeeklyTemplate {
  weekly: (number | null)[]
  overrides: Record<string, number>
  confirmed: Map<string, number>
}

export function weekdayOf(localDate: string): number {
  const stamp = Date.parse(`${localDate}T00:00:00Z`)
  return (new Date(stamp).getUTCDay() + 6) % 7
}

/** 批量把选中周几的模板值设为同一每日上限；未选中的星期保持原值。 */
export function applyBatch(
  weekly: (number | null)[],
  selectedWeekdays: number[],
  minutes: number | null,
): (number | null)[] {
  const next = [...weekly]
  for (const index of selectedWeekdays) {
    if (Number.isInteger(index) && index >= 0 && index < next.length) next[index] = minutes
  }
  return next
}

/** 某个日期的可用分钟：已确认 > 日期例外 > 每周模板；未知返回 null。 */
export function resolveDayMinutes(localDate: string, template: WeeklyTemplate): number | null {
  const confirmed = template.confirmed.get(localDate)
  if (confirmed !== undefined) return confirmed
  const override = template.overrides[localDate]
  if (override !== undefined) return override
  return template.weekly[weekdayOf(localDate)] ?? null
}

export interface ExpandedDay {
  local_date: string
  available_minutes: number
}

/** 展开日期范围：只外发已知值（合法整数分钟），未知日期不出现在结果里。 */
export function expandTemplate(dates: string[], template: WeeklyTemplate): ExpandedDay[] {
  const result: ExpandedDay[] = []
  for (const local_date of dates) {
    const minutes = resolveDayMinutes(local_date, template)
    if (minutes !== null && Number.isInteger(minutes) && minutes >= 0 && minutes <= 1440) {
      result.push({ local_date, available_minutes: minutes })
    }
  }
  return result
}

export function unknownDates(dates: string[], template: WeeklyTemplate): string[] {
  return dates.filter(local_date => resolveDayMinutes(local_date, template) === null)
}
