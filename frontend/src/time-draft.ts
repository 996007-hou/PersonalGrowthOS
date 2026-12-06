/* 时间草稿快照与离开状态（共同接口 B 提供，纯函数可独立测试）。
   只恢复“输入”，不是已保存来源、不授权任何业务动作；
   旧 revision 的快照恢复后必须重新预览核对（needs_review），不直接当已保存。 */

import type { TimeProfile, TimeSource } from './time-api'

export interface ManualScheduleForm {
  open: boolean
  name: string
  kind: TimeSource['kind']
  start: string
  end: string
  from_date: string
  until_date: string
  interval: number
  days: number[]
}

/** 每周上限的“输入态”：null = 待设置（用户把这一格清空），与明确 0（当天不安排）
    和已保存的旧业务值分开。profile.limits 只能放整数分钟，装不下“待设置”。 */
export const WEEKDAY_COUNT = 7
export type LimitInputs = (number | null)[]

export interface TimeDraftSnapshot {
  schema_version: 1
  base_revision: number
  sources: TimeSource[]
  profile_enabled: boolean
  profile: TimeProfile | null
  /** 每周上限输入态（权威）：null 表示待设置；缺省时按 profile.limits 回退（旧快照）。 */
  limit_inputs?: LimitInputs | null
  panel: 'schedule' | 'settings' | 'adjust'
  selected_date: string
  manual_form: ManualScheduleForm | null
}

export type DraftRestoreResult = {
  status: 'restored' | 'needs_review' | 'rejected'
  message?: string
}

export type LeaveState = {
  kind: 'clean' | 'dirty' | 'preview' | 'busy' | 'unknown'
  reason: string
  canPersist: boolean
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

/** 重复安排表单的初始值（与 TimeSettings 的默认字段一致）。 */
export function manualFormPristine(): ManualScheduleForm {
  return {
    open: false,
    name: '',
    kind: 'work',
    start: '19:00',
    end: '20:00',
    from_date: '2026-10-12',
    until_date: '2027-10-11',
    interval: 1,
    days: [0, 3],
  }
}

/** 是否有真实待提交输入（与初始值不同即算，不因只是展开表单而算脏）。 */
export function isManualFormPending(form: ManualScheduleForm): boolean {
  const base = manualFormPristine()
  return form.name.trim() !== base.name
    || form.kind !== base.kind
    || form.start !== base.start
    || form.end !== base.end
    || form.from_date !== base.from_date
    || form.until_date !== base.until_date
    || form.interval !== base.interval
    || form.days.length !== base.days.length
    || form.days.some((day, index) => day !== base.days[index])
}

/** 上限输入态校验：长度固定 7，每格是 null（待设置）或 0–1440 的整数分钟。
    注意：0 是“明确不安排”，必须与 null 分开，不得在恢复时被当成待设置或被旧值覆盖。 */
export function isLimitInputs(value: unknown): value is LimitInputs {
  return Array.isArray(value) && value.length === WEEKDAY_COUNT
    && value.every(item => item === null || (typeof item === 'number' && Number.isInteger(item) && item >= 0 && item <= 1440))
}

/** 已保存/默认 profile → 上限输入态；缺失或非法一律当“待设置”，不编造分钟数。 */
export function limitsFromProfile(profile: TimeProfile | null): LimitInputs {
  const limits: unknown = profile?.limits
  return Array.from({ length: WEEKDAY_COUNT }, (_, index) => {
    const value = Array.isArray(limits) ? limits[index] : null
    return typeof value === 'number' && Number.isInteger(value) && value >= 0 && value <= 1440 ? value : null
  })
}

/** 快照 → 上限输入态：优先 limit_inputs（可含待设置 null），旧快照回退已保存整数分钟。 */
export function limitInputsOf(snapshot: TimeDraftSnapshot): LimitInputs {
  return isLimitInputs(snapshot.limit_inputs) ? [...snapshot.limit_inputs] : limitsFromProfile(snapshot.profile)
}

/** 待设置的星期序号：预览/保存前必须为空，否则不能把旧业务值当新值提交。 */
export function pendingLimitIndexes(inputs: LimitInputs): number[] {
  return inputs.map((value, index) => value === null ? index : -1).filter(index => index >= 0)
}

/** 输入态是否与已保存值一致：待设置(null) 与已保存分钟数不同即为脏。 */
export function sameLimitInputs(a: LimitInputs, b: LimitInputs): boolean {
  return a.length === b.length && a.every((value, index) => value === b[index])
}

/* —— 深校验 —— 快照里每个嵌套结构都要能安全落到组件状态：缺字段、错类型、无效嵌套一律拒绝。
   原则：先完整验证（返回一份新副本），再由调用方一次性应用；验证失败时不碰任何现有输入、不抛错。 */
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const CLOCK_RE = /^([01]\d|2[0-3]):[0-5]\d$/
const KINDS: TimeSource['kind'][] = ['course', 'work', 'rest']
const PANELS = ['schedule', 'settings', 'adjust']

const isDate = (value: unknown): value is string => typeof value === 'string' && DATE_RE.test(value)
  && Number.isFinite(Date.parse(`${value}T00:00:00Z`))
  && new Date(`${value}T00:00:00Z`).toISOString().slice(0, 10) === value
const isClock = (value: unknown): value is string => typeof value === 'string' && CLOCK_RE.test(value)
const isIntBetween = (value: unknown, min: number, max: number): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max
const isIntAtLeast = (value: unknown, min: number): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= min
const isStringArray = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every(item => typeof item === 'string')
const isWeekdayArray = (value: unknown): value is number[] =>
  Array.isArray(value) && value.every(item => isIntBetween(item, 0, 6))

/** 深拷贝纯数据（仅供已验证的快照使用；不含函数/循环引用）。 */
function cloneDeep<T>(value: T): T {
  if (Array.isArray(value)) return value.map(item => cloneDeep(item)) as unknown as T
  if (isRecord(value)) {
    const out: Record<string, unknown> = {}
    for (const [key, item] of Object.entries(value)) out[key] = cloneDeep(item)
    return out as unknown as T
  }
  return value
}

function isTimeRule(value: unknown): boolean {
  if (!isRecord(value)) return false
  return typeof value.rule_key === 'string' && typeof value.title === 'string'
    && isWeekdayArray(value.days)
    && isIntBetween(value.start, 0, 1440) && isIntBetween(value.end, 0, 1440)
    && isDate(value.from_date) && isDate(value.until_date)
    && isIntAtLeast(value.interval, 1) && typeof value.active === 'boolean'
    && isStringArray(value.excluded_dates) && typeof value.teacher === 'string'
    && typeof value.location === 'string' && typeof value.week_label === 'string'
    && Array.isArray(value.periods) && value.periods.every(item => isIntAtLeast(item, 0))
    && isStringArray(value.review_notes)
}

function isImportedEvent(value: unknown): boolean {
  if (!isRecord(value)) return false
  return typeof value.instance_key === 'string' && typeof value.uid === 'string'
    && typeof value.recurrence_id === 'string' && isDate(value.local_date) && typeof value.title === 'string'
    && isIntBetween(value.start, 0, 1440) && isIntBetween(value.end, 0, 1440)
    && typeof value.all_day === 'boolean' && typeof value.transparent === 'boolean'
    && typeof value.location === 'string'
}

function isCalendarEnvelope(value: unknown): boolean {
  if (!isRecord(value)) return false
  if (!Array.isArray(value.events) || !value.events.every(isImportedEvent)) return false
  if (!Array.isArray(value.coverage_ranges)
    || !value.coverage_ranges.every(range => isRecord(range) && isDate(range.from_date) && isDate(range.until_date))) return false
  if (typeof value.content_digest !== 'string') return false
  return value.floating_timezone === null || value.floating_timezone === 'Asia/Shanghai' || value.floating_timezone === 'UTC'
}

export function isTimeSource(value: unknown): value is TimeSource {
  if (!isRecord(value)) return false
  if (value.source_id !== null && typeof value.source_id !== 'string') return false
  if (value.origin_key !== null && typeof value.origin_key !== 'string') return false
  if (typeof value.name !== 'string' || !KINDS.includes(value.kind as TimeSource['kind'])) return false
  if (typeof value.enabled !== 'boolean' || typeof value.requires_coverage !== 'boolean') return false
  if (!isDate(value.from_date) || !isDate(value.until_date) || typeof value.origin !== 'string') return false
  if (!isStringArray(value.notes) || !Array.isArray(value.rules) || !value.rules.every(isTimeRule)) return false
  if (value.calendar !== undefined && value.calendar !== null && !isCalendarEnvelope(value.calendar)) return false
  return true
}

export function isTimeProfile(value: unknown): value is TimeProfile {
  if (!isRecord(value)) return false
  if (value.timezone !== 'Asia/Shanghai') return false
  if (!isDate(value.from_date) || !isDate(value.until_date)) return false
  if (!Array.isArray(value.limits) || value.limits.length !== WEEKDAY_COUNT) return false
  if (!value.limits.every(item => isIntBetween(item, 0, 1440))) return false
  if (!Array.isArray(value.windows) || value.windows.length !== WEEKDAY_COUNT) return false
  if (!value.windows.every(day => Array.isArray(day)
    && day.every(window => isRecord(window) && isIntBetween(window.start, 0, 1440) && isIntBetween(window.end, 0, 1440)))) return false
  if (typeof value.light_enabled !== 'boolean' || !isIntBetween(value.light_limit, 0, 1440)) return false
  return isIntAtLeast(value.busy_threshold, 0) && isIntAtLeast(value.buffer_minutes, 0) && isIntAtLeast(value.minimum_block, 0)
}

/** 半填写的表单只要每个字段本身合法就允许恢复（未填的用语义默认值，不因“没填完”判损坏）。 */
export function isManualScheduleForm(value: unknown): value is ManualScheduleForm {
  if (!isRecord(value)) return false
  return typeof value.open === 'boolean' && typeof value.name === 'string'
    && KINDS.includes(value.kind as TimeSource['kind'])
    && (value.start === '' || isClock(value.start)) && (value.end === '' || isClock(value.end))
    && (value.from_date === '' || isDate(value.from_date)) && (value.until_date === '' || isDate(value.until_date))
    && isIntAtLeast(value.interval, 1) && isWeekdayArray(value.days)
}

export type DraftSnapshotCheck = { ok: true; snapshot: TimeDraftSnapshot } | { ok: false; reason: string }

/** 一次性验证 + 返回可安全应用的新副本；任何一处不合格都给出人能看懂的原因。 */
export function checkDraftSnapshot(value: unknown): DraftSnapshotCheck {
  if (!isRecord(value)) return { ok: false, reason: '不是一个对象' }
  if (value.schema_version !== 1) return { ok: false, reason: `schema_version 应为 1，实际是 ${String(value.schema_version)}` }
  if (!isIntAtLeast(value.base_revision, 0)) return { ok: false, reason: 'base_revision 不是非负整数' }
  if (!Array.isArray(value.sources)) return { ok: false, reason: 'sources 不是数组' }
  const badSource = value.sources.findIndex(item => !isTimeSource(item))
  if (badSource >= 0) return { ok: false, reason: `sources[${badSource}] 缺字段或类型不对` }
  if (typeof value.profile_enabled !== 'boolean') return { ok: false, reason: 'profile_enabled 不是布尔值' }
  if (value.profile !== null && !isTimeProfile(value.profile)) {
    return { ok: false, reason: 'profile 缺字段：需要 Asia/Shanghai 时区、起止日期、7 天的整数分钟上限与时段、以及各项开关' }
  }
  // limit_inputs 允许缺省（旧快照）或 null（不接管），一旦给出就必须是 7 格 null 或整数分钟
  if (value.limit_inputs !== undefined && value.limit_inputs !== null && !isLimitInputs(value.limit_inputs)) {
    return { ok: false, reason: 'limit_inputs 不是 7 格 null 或 0–1440 的整数分钟' }
  }
  if (!PANELS.includes(String(value.panel))) return { ok: false, reason: 'panel 不是 schedule/settings/adjust' }
  if (!isDate(value.selected_date)) return { ok: false, reason: 'selected_date 不是 YYYY-MM-DD' }
  if (value.manual_form !== null && !isManualScheduleForm(value.manual_form)) {
    return { ok: false, reason: 'manual_form 缺字段或类型不对（需要名称/类型/HH:MM 起止/日期/间隔/星期）' }
  }
  return {
    ok: true,
    snapshot: {
      schema_version: 1,
      base_revision: value.base_revision,
      sources: cloneDeep(value.sources as TimeSource[]),
      profile_enabled: value.profile_enabled,
      profile: value.profile === null ? null : cloneDeep(value.profile as TimeProfile),
      limit_inputs: value.limit_inputs === undefined || value.limit_inputs === null ? null : [...(value.limit_inputs as LimitInputs)],
      panel: value.panel as TimeDraftSnapshot['panel'],
      selected_date: value.selected_date,
      manual_form: value.manual_form === null ? null : cloneDeep(value.manual_form as ManualScheduleForm),
    },
  }
}

export function isTimeDraftSnapshot(value: unknown): value is TimeDraftSnapshot {
  return checkDraftSnapshot(value).ok
}

export function leaveStateOf(input: {
  loaded: boolean
  busy: boolean
  preview: boolean
  dirty: boolean
}): LeaveState {
  if (!input.loaded) return { kind: 'unknown', reason: '本机时间设置尚未读取，离开状态未知。', canPersist: false }
  if (input.busy) return { kind: 'busy', reason: '正在与本机服务通信，请等待本次请求结束。', canPersist: false }
  if (input.preview) return { kind: 'preview', reason: '有等待确认的预览：请先确认或放弃后再离开。', canPersist: true }
  if (input.dirty) return { kind: 'dirty', reason: '时间设置有未保存的更改，可保存草稿后离开。', canPersist: true }
  return { kind: 'clean', reason: '没有未保存的时间更改。', canPersist: true }
}

/** 恢复决策：先看能不能恢复（快照完整、已读取、不忙、无待确认预览），再看是否需要复核。
    顺序固定：坏快照在任何状态下都先被拒，且不抛错、不动现有输入。 */
export function restoreOutcome(params: {
  snapshot: unknown
  currentRevision: number
  busy: boolean
  preview: boolean
  loaded?: boolean
}): DraftRestoreResult {
  const checked = checkDraftSnapshot(params.snapshot)
  if (!checked.ok) {
    return { status: 'rejected', message: `快照格式不完整（${checked.reason}），未恢复任何输入。` }
  }
  if (params.loaded === false) {
    return { status: 'rejected', message: '本机时间设置尚未读取完成，现在恢复会落在未知状态上；请等读取完成再恢复草稿。' }
  }
  if (params.busy) {
    return { status: 'rejected', message: '正在与本机服务通信，请稍后再恢复草稿。' }
  }
  if (params.preview) {
    return { status: 'rejected', message: '有等待确认的预览：请先确认或放弃，再恢复草稿，避免丢失待确认内容。' }
  }
  if (checked.snapshot.base_revision !== params.currentRevision) {
    return {
      status: 'needs_review',
      message: `草稿基于修订 ${checked.snapshot.base_revision}，当前已保存修订是 ${params.currentRevision}。已恢复输入，请重新预览并核对后再保存；恢复的不是已保存来源。`,
    }
  }
  return { status: 'restored', message: '草稿输入已恢复；尚未保存，预览确认后才会写入本机。' }
}
