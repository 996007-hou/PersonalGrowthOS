import type { CalendarDay, TimeProfile } from './time-api'

export interface PracticeSlot { start: number; end: number; gap_start: number; gap_end: number }
export interface SlotSuggestions { state: 'available' | 'unknown' | 'full'; slots: PracticeSlot[]; reserved_minutes: number }
const union = (intervals: { start: number; end: number }[]) => {
  const merged: { start: number; end: number }[] = []
  for (const item of [...intervals].sort((a, b) => a.start - b.start)) {
    const previous = merged.at(-1)
    if (previous && item.start <= previous.end) previous.end = Math.max(previous.end, item.end)
    else merged.push({ ...item })
  }
  return merged
}

// Suggested clock times only: saved date budgets are a reference, not a clock constraint.
export function suggestPracticeSlots(day: CalendarDay, minutes: number, goalId: string, profile: TimeProfile | null = null): SlotSuggestions {
  const otherTasks = day.tasks.filter(task => task.goal_id !== goalId)
  const reserved = otherTasks.reduce((sum, task) => sum + task.planned_minutes, 0)
  const unclocked = otherTasks.filter(task => task.start_minute === undefined || task.start_minute === null).reduce((sum, task) => sum + task.planned_minutes, 0)
  const result = (state: SlotSuggestions['state'], slots: PracticeSlot[] = []): SlotSuggestions => ({ state, slots, reserved_minutes: reserved })
  if (!day.coverage_known) return result('unknown')
  if (!Number.isInteger(minutes) || minutes < 1 || minutes > 1440) return result('full')
  const active = profile && profile.from_date <= day.local_date && day.local_date <= profile.until_date ? profile : null
  const weekday = (new Date(day.local_date + 'T00:00:00Z').getUTCDay() + 6) % 7
  const windows = active?.windows[weekday] ?? [{ start: 480, end: 1320 }]
  const buffer = active?.buffer_minutes ?? 0
  const occupied = union([...day.events.filter(event => !event.transparent).map(event => ({ start: Math.max(0, event.start - buffer), end: Math.min(1440, event.end + buffer) })), ...otherTasks.filter(task => task.start_minute !== undefined && task.start_minute !== null && task.end_minute !== undefined && task.end_minute !== null).map(task => ({ start: task.start_minute!, end: task.end_minute! }))])
  const gaps: { start: number; end: number }[] = []
  for (const window of union(windows)) {
    let start = window.start
    for (const event of occupied) {
      if (event.end <= start || event.start >= window.end) continue
      if (event.start > start) gaps.push({ start, end: Math.min(event.start, window.end) })
      start = Math.max(start, event.end)
      if (start >= window.end) break
    }
    if (start < window.end) gaps.push({ start, end: window.end })
  }
  if (gaps.reduce((sum, gap) => sum + gap.end - gap.start, 0) < minutes + unclocked) return result('full')
  const slots: PracticeSlot[] = []
  // Afternoon first, then evening and morning. These are suggestions, never saved defaults.
  for (const preferred of [780, 1140, 540, 480]) {
    const gap = gaps.find(item => Math.ceil(Math.max(item.start, preferred) / 10) * 10 + minutes <= item.end)
    if (!gap) continue
    const start = Math.ceil(Math.max(gap.start, preferred) / 10) * 10
    if (!slots.some(slot => slot.start === start)) slots.push({ start, end: start + minutes, gap_start: gap.start, gap_end: gap.end })
  }
  for (const gap of gaps) {
    if (gap.end - gap.start >= minutes && !slots.some(slot => slot.start === gap.start)) {
      slots.push({ start: gap.start, end: gap.start + minutes, gap_start: gap.start, gap_end: gap.end })
    }
  }
  return slots.length ? result('available', slots.slice(0, 3)) : result('full')
}
