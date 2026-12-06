/* 共用时长换算（纯函数，无Vue依赖）。
   约定：业务值一律是规范化整数分钟；小时/分钟只是展示方式。
   2小时=120分钟、1.5小时=90分钟；切换单位不改变实际分钟数。 */

export type DurationUnit = 'minutes' | 'hours'

export interface DurationLimits {
  allowZero?: boolean
  maxMinutes?: number
}

/** 规范化分钟 → 输入框展示文本（单位只是展示）。 */
export function minutesToDisplay(minutes: number, unit: DurationUnit): string {
  if (!Number.isFinite(minutes)) return ''
  if (unit === 'minutes') return String(Math.round(minutes))
  return String(Number((minutes / 60).toFixed(2)))
}

/** 输入框文本 → 规范化整数分钟；空串或非法输入返回 null（未知，不猜测）。
    小时允许正常编辑中的小数文本（“1.”、“.5”、“1.5”）：逐字输入不中途归零；
    仍拒绝负号、字母、超过两位小数（如 1.234）。
    精度规则：只有可换算为整数分钟的时长才有效（1.5h=90、0.05h=3）；
    0.01h=0.6分钟这类值直接判无效，绝不四舍五入成1分钟。 */
export function displayToMinutes(text: string, unit: DurationUnit): number | null {
  const trimmed = text.trim()
  if (!trimmed) return null
  if (unit === 'minutes') {
    if (!/^\d+$/.test(trimmed)) return null
    return Number(trimmed)
  }
  if (!/^\d*(\.\d{0,2})?$/.test(trimmed)) return null
  const value = Number(trimmed)
  if (!Number.isFinite(value)) return null // “.” 等仅标点的中间态：尚未形成数字
  const exact = value * 60
  const minutes = Math.round(exact)
  if (Math.abs(exact - minutes) > 1e-9) return null // 0.6 分钟等非整数分钟：无效
  return minutes
}

/** 逐字输入决策（纯函数）：无效文本保留原编辑文字与旧值，不静默改值。 */
export type InputPlan =
  | { action: 'set'; minutes: number | null; message: string; valid: boolean }
  | { action: 'keep'; message: string; valid: false }

export function planInput(raw: string, unit: DurationUnit, limits: DurationLimits = {}): InputPlan {
  const trimmed = raw.trim()
  if (!trimmed) return { action: 'set', minutes: null, message: '', valid: true }
  const minutes = displayToMinutes(trimmed, unit)
  if (minutes === null) {
    // 区分“格式非法”与“无法换算为整数分钟”，都保留原编辑文字与既有值
    const wellFormed = unit === 'hours' ? /^\d*(\.\d{0,2})?$/.test(trimmed) && Number.isFinite(Number(trimmed)) : /^\d+$/.test(trimmed)
    const message = wellFormed
      ? '无法换算为整数分钟的时长（例如 1.5 小时 = 90 分钟）；已保留你输入的文字，未改数值。'
      : unit === 'hours' ? '请填写不超过两位小数的小时数，例如 1.5。' : '请填写整数分钟，例如 90。'
    return { action: 'keep', message, valid: false }
  }
  const check = checkMinutes(minutes, limits)
  return { action: 'set', minutes, message: check.message, valid: check.ok }
}

/** 分钟 → “1小时30分钟”式摘要。 */
export function formatDuration(minutes: number): string {
  if (!Number.isInteger(minutes) || minutes < 0) return ''
  if (minutes === 0) return '0分钟'
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  if (!hours) return `${rest}分钟`
  if (!rest) return `${hours}小时`
  return `${hours}小时${rest}分钟`
}

export interface DurationCheck {
  ok: boolean
  message: string
}

/** 校验规范化分钟。null 表示尚未填写（不报错，交上层决定是否允许保存）。 */
export function checkMinutes(minutes: number | null, limits: DurationLimits = {}): DurationCheck {
  const max = limits.maxMinutes ?? 1440
  if (minutes === null) return { ok: true, message: '' }
  if (!Number.isInteger(minutes)) return { ok: false, message: '请填写能换算成整数分钟的时长。' }
  if (minutes < 0) return { ok: false, message: '时长不能是负数。' }
  if (minutes === 0 && !limits.allowZero) return { ok: false, message: '请填写大于 0 的时长；只有可用时间可以明确填 0 表示当天不安排。' }
  if (minutes > max) return { ok: false, message: `时长不能超过 ${max} 分钟。` }
  return { ok: true, message: '' }
}
