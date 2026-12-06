/** Initial local extraction: copy explicit intent, keep uncertain conditions editable. */
export type GoalFrequency = 'daily' | 'weekly' | null

export interface RecognizedTask {
  title: string
  minutes: number | null
  daily: boolean
  /** 增量可选字段：明确频率；未明确/矛盾时为 null，不猜测。 */
  frequency?: GoalFrequency
}

/** 识别结果来源凭据：供合并层判断过期（描述或 today 变化即不得回灌）。 */
export interface RecognitionBasis {
  message: string
  today: string
}

export interface RecognizedGoal {
  title: string
  successCriteria: string
  tasks: RecognizedTask[]
  startOn: string | null
  deadline: string | null
  notes: string[]
  /** 增量可选字段：目标级明确频率；未明确/矛盾时为 null。 */
  frequency?: GoalFrequency
  /** 增量可选字段：本次识别的来源凭据（描述与 today）。 */
  basis?: RecognitionBasis
}

const MS_PER_DAY = 86400000
const MAX_DATE_MS = 8.64e15
/** 合法期间边界（月数）：超出一律待补充，不进日期计算。 */
export const MAX_PERIOD_MONTHS = 1200

/** 安全日偏移：非有限安全整数/非法日期/超出 Date 范围一律返回 null，绝不抛错。 */
export function safePlus(day: string, n: number): string | null {
  if (!Number.isSafeInteger(n)) return null
  const base = Date.parse(day + 'T00:00:00Z')
  if (!Number.isFinite(base)) return null
  const ms = base + n * MS_PER_DAY
  if (!Number.isFinite(ms) || Math.abs(ms) > MAX_DATE_MS) return null
  const value = new Date(ms)
  return Number.isNaN(value.getTime()) ? null : value.toISOString().slice(0, 10)
}
const datePattern = /(?:\d{4}-\d{1,2}-\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]?)/g

function calendarDate(text: string, year: number): string | null {
  const parts = text.match(/\d+/g)?.map(Number) ?? []
  const [y, m, d] = parts.length === 3 ? parts : [year, ...parts]
  if (!y || !m || !d) return null
  const value = new Date(Date.UTC(y, m - 1, d))
  return value.getUTCFullYear() === y && value.getUTCMonth() === m - 1 && value.getUTCDate() === d
    ? value.toISOString().slice(0, 10) : null
}

/* ---------- 中文数字与时长（子项1）：分钟始终 integer|null，未知/范围/矛盾不填 0 ---------- */

const CN_DIGITS: Record<string, number> = {
  零: 0, 〇: 0, 一: 1, 壹: 1, 二: 2, 两: 2, 贰: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9,
}
const CN_NUM_SRC = '\\d+(?:\\.\\d+)?|[一壹二贰两三四五六七八九]?十[一二两三四五六七八九]?|半|零|〇|一|壹|二|两|贰|三|四|五|六|七|八|九'

function cnValue(raw: string | undefined): number | null {
  if (raw == null) return null
  const text = raw.trim()
  if (!text) return null
  if (/^\d+(?:\.\d+)?$/.test(text)) return Number(text)
  if (text === '半') return 0.5
  const ten = text.indexOf('十')
  if (ten >= 0) {
    const tensPart = text.slice(0, ten)
    const onesPart = text.slice(ten + 1)
    const tens = tensPart ? (CN_DIGITS[tensPart] ?? null) : 1
    const ones = onesPart ? (CN_DIGITS[onesPart] ?? null) : 0
    if (tens == null || ones == null) return null
    return tens * 10 + ones
  }
  return text.length === 1 ? (CN_DIGITS[text] ?? null) : null
}

function toIntMinutes(value: number): number | null {
  return Number.isInteger(value) && value >= 1 && value <= 1440 ? value : null
}

function durationMinutes(raw: string): number | null {
  const text = raw.replace(/\s+/g, '')
  if (!text || text.startsWith('几')) return null
  if (text === '半小时' || text === '半个小时') return 30
  const combined = text.match(new RegExp(`^(${CN_NUM_SRC})个?小时(${CN_NUM_SRC})分钟$`))
  if (combined) {
    const hours = cnValue(combined[1])
    const minutes = cnValue(combined[2])
    return hours == null || minutes == null ? null : toIntMinutes(hours * 60 + minutes)
  }
  const halfMore = text.match(new RegExp(`^(${CN_NUM_SRC})个半小时$`))
  if (halfMore) {
    const hours = cnValue(halfMore[1])
    return hours == null ? null : toIntMinutes(hours * 60 + 30)
  }
  const hours = text.match(new RegExp(`^(${CN_NUM_SRC})个?小时$`))
  if (hours) {
    const amount = cnValue(hours[1])
    return amount == null ? null : toIntMinutes(amount * 60)
  }
  const minutes = text.match(new RegExp(`^(${CN_NUM_SRC})分钟$`))
  if (minutes) {
    const amount = cnValue(minutes[1])
    return amount == null ? null : toIntMinutes(amount)
  }
  return null
}

/** 单个时长片段：能确定才是分钟值；范围/大概/未知/负数/不支持保留原因，不猜数也不写 0。 */
export interface DurationMention {
  index: number
  raw: string
  minutes: number | null
  scope: 'daily' | 'weekly' | 'per_item' | 'free'
  uncertain: 'range' | 'approx' | 'unknown' | 'negative' | 'unsupported' | null
}

/* 数字串完整性：数字必须以完整数字串出现，禁止从“二十五”里截出“十五”。 */
const NUM_RUN_SRC = '\\d+(?:\\.\\d+)?|[零〇一壹二贰两三叁四五六七八九十拾百佰千仟万亿亿半]+'

function numeralRuns(text: string): Array<[number, number]> {
  return [...text.matchAll(new RegExp(NUM_RUN_SRC, 'g'))].map(match => {
    const index = match.index ?? 0
    return [index, index + match[0].length] as [number, number]
  })
}

/** 匹配片段若与某个数字串只部分重叠，说明它从完整数字内部截了后缀/前缀，必须拒绝。 */
function partialNumeralOverlap(text: string, start: number, end: number): boolean {
  return numeralRuns(text).some(([from, to]) => from < end && to > start && !(from >= start && to <= end))
}

const NEGATIVE_TAIL = /(?:[-－—−]|负|减)$/
const UNSUPPORTED_UNIT_AFTER = /^[\s]*(?:个)?(?:小时|分钟)/
const PERIOD_UNIT_AFTER = /^[\s]*(?:个)?(?:天|周|星期|礼拜)|^[\s]*个\s*(?:月|年)/

const DURATION_TOKEN_SRC = [
  `(?:${CN_NUM_SRC})个?小时(?:${CN_NUM_SRC})分钟`,
  `半(?:个)?小时`,
  `(?:${CN_NUM_SRC})个半小时`,
  `(?:${CN_NUM_SRC})个?小时`,
  `(?:${CN_NUM_SRC})分钟`,
].join('|')
const RANGE_TOKEN_SRC = `(?:${CN_NUM_SRC})(?:至|到|－|—|~|-)(?:${CN_NUM_SRC})个?(?:小时|分钟)`
const APPROX_PAIR_SRC = `(?:一|二|两|三|四|五)(?:一|二|三)个?(?:小时|分钟)`
const UNCERTAIN_HINT = '大约|大概|左右|上下|差不多|可能|若干'
const FREQ_PREFIX_SRC = '每天|每日|天天|一天|每周|每星期|每次|每篇|每项|每步'
const freqTail = new RegExp(`(?:${FREQ_PREFIX_SRC})[^，,。；;：:！!？?\\n]{0,6}$`)

function scopeOf(prefix: string): DurationMention['scope'] {
  const tail = prefix.match(freqTail)?.[0] ?? ''
  if (/^(?:每天|每日|天天|一天)/.test(tail)) return 'daily'
  if (/^(?:每周|每星期)/.test(tail)) return 'weekly'
  if (/^(?:每次|每篇|每项|每步)/.test(tail)) return 'per_item'
  return 'free'
}

/** 扫描文本中的时长表达（含范围/大概/未知/负数/不支持），按出现顺序返回。 */
export function parseDurationMentions(text: string): DurationMention[] {
  const taken: Array<[number, number]> = []
  const overlaps = (start: number, end: number) => taken.some(([from, to]) => start < to && end > from)
  const mentions: DurationMention[] = []
  const scan = (pattern: string, uncertain: DurationMention['uncertain']) => {
    for (const match of text.matchAll(new RegExp(pattern, 'g'))) {
      let index = match.index ?? 0
      let raw = match[0]
      if (partialNumeralOverlap(text, index, index + raw.length)) continue
      let resolved = uncertain
      if (!resolved) {
        const beforeRun = text.slice(0, index).match(/[^\s，,。；;：:！!？?]+$/)?.[0] ?? ''
        if (NEGATIVE_TAIL.test(beforeRun)) {
          const marker = beforeRun.slice(-1)
          index -= marker.length
          raw = marker + raw
          resolved = 'negative'
        }
      }
      const end = index + raw.length
      if (overlaps(index, end)) continue
      taken.push([index, end])
      const prefix = text.slice(Math.max(0, index - 14), index)
      const suffix = text.slice(end, end + 4)
      const approx = !resolved && (new RegExp(UNCERTAIN_HINT).test(prefix) || new RegExp(UNCERTAIN_HINT).test(suffix))
      if (approx) resolved = 'approx'
      const minutes = resolved ? null : durationMinutes(raw)
      if (!resolved && minutes == null) resolved = 'unsupported'
      mentions.push({ index, raw, minutes, scope: scopeOf(prefix), uncertain: resolved })
    }
  }
  scan(RANGE_TOKEN_SRC, 'range')
  scan(APPROX_PAIR_SRC, 'approx')
  scan(`几\\s*个?\\s*(?:小时|分钟)`, 'unknown')
  scan(DURATION_TOKEN_SRC, null)
  // 数字本身不支持/非法（如“一百五十分钟”“0小时”）时保持待核对并说明，绝不猜数。
  for (const [from, to] of numeralRuns(text)) {
    if (overlaps(from, to)) continue
    const after = text.slice(to)
    const unit = after.match(UNSUPPORTED_UNIT_AFTER)
    if (!unit) continue
    const end = to + unit[0].length
    if (overlaps(from, end)) continue
    taken.push([from, end])
    const prefix = text.slice(Math.max(0, from - 14), from)
    mentions.push({
      index: from,
      raw: text.slice(from, end).trim(),
      minutes: null,
      scope: scopeOf(prefix),
      uncertain: 'unsupported',
    })
  }
  return mentions.sort((a, b) => a.index - b.index)
}

function resolveScope(mentions: DurationMention[], scope: DurationMention['scope']): { value: number | null; notes: string[]; conflicted: boolean } {
  const scoped = mentions.filter(item => item.scope === scope)
  if (!scoped.length) return { value: null, notes: [], conflicted: false }
  const values = [...new Set(scoped.map(item => item.minutes).filter((value): value is number => value != null))]
  if (values.length > 1) return { value: null, notes: ['多处时长不一致，请核对。'], conflicted: true }
  if (values.length === 1) return { value: values[0]!, notes: [], conflicted: false }
  const reasons = new Set(scoped.map(item => item.uncertain))
  const notes = reasons.has('range') ? ['时长是范围表达，未自动填写分钟。']
    : reasons.has('approx') ? ['时长是大概值，未自动填写分钟。']
      : reasons.has('unknown') ? ['时长数量不明确，未自动填写分钟。']
        : reasons.has('negative') ? ['时长为负数或不合法，未自动填写分钟，请核对。']
          : reasons.has('unsupported') ? ['时长数值不支持或不合法，未自动填写分钟，请核对。']
            : ['补充每项任务的预计分钟。']
  return { value: null, notes, conflicted: false }
}

const FILLER_TAIL = /(?:都|要|得|会|可以|能|花|用|去|预计|需要|用时|\s)*$/

/** 只清理约束碎片本身（频率词+助词+时长），保留“跑步/学习英语”这类内容词。 */
function stripDurationFragments(text: string): string {
  let out = text
  for (const mention of [...parseDurationMentions(text)].sort((a, b) => b.index - a.index)) {
    let start = mention.index
    let end = mention.index + mention.raw.length
    const filler = out.slice(0, start).match(FILLER_TAIL)?.[0] ?? ''
    start -= filler.length
    const freq = out.slice(0, start).match(new RegExp(`(?:${FREQ_PREFIX_SRC})$`))
    if (freq) start -= freq[0].length
    const hint = out.slice(end).match(new RegExp(`^(?:${UNCERTAIN_HINT})`))
    if (hint) end += hint[0].length
    out = out.slice(0, start) + ' ' + out.slice(end)
  }
  return out
}

/** 时间约束碎片（期限/频率/时长）：只做标题清理；期限日期计算见 resolveRelativePeriods。 */
const periodFragment = new RegExp(
  `(?:接下来|未来|今后|之后|以后|计划|打算|持续|共|总共|在|用|花)?\\s*的?\\s*(?:${CN_NUM_SRC})\\s*个?\\s*(?:月|年|周|星期|天)(?:内|左右|前后)?`
  + `|(?:接下来|今后|以后|之后|将来)`
  + `|(?:下|这|本|上)\\s*个?\\s*(?:月|周|星期|年)(?:底|初|末|中|左右)?`
  + `|尽快|长期|改天|近期`,
  'g',
)
const pureConstraint = new RegExp(
  `^(?:${FREQ_PREFIX_SRC})?\\s*(?:都|要|得|会|可以|能|花|用|去|预计|需要|用时)?\\s*(?:${UNCERTAIN_HINT})?\\s*(?:${RANGE_TOKEN_SRC}|${APPROX_PAIR_SRC}|${DURATION_TOKEN_SRC}|(?:${CN_NUM_SRC})\\s*个?\\s*(?:月|年|周|星期|天))\\s*(?:${UNCERTAIN_HINT}|内|左右|前后)?\\s*$`
  + `|^(?:${FREQ_PREFIX_SRC})$`,
)

function clean(text: string): string {
  return stripDurationFragments(
    text.replace(/^(?:我(?:想要|想|要|希望|计划|打算)|请帮我|目标是)\s*/, '')
      .replace(/^(?:先|然后|再|接着|最后)\s*/, '')
      .replace(datePattern, '')
      .replace(periodFragment, ' '),
  )
    .replace(/(?:从|到|截至|截止|期限|开始|结束|之前|前|后|为|是|至|内|以内|之内|左右|前后)\s*$/g, '')
    .replace(/^(?:在|从)\s*(?:前|内|到|至)?\s*/, '')
    .replace(/^(?:去|来)(?=[学习练看写读听说做背考准复锻健跑游完成])/, '')
    .replace(/^(?:每天|每日|天天|一天|每周|每星期)\s*/, '')
    .replace(/(?:每天|每日|天天|一天|每周|每星期)\s*$/, '')
    .replace(/^[\s，,。；;：:至到]+|[\s，,。；;：:]+$/g, '').trim()
}

/* ---------- 相对期限（子项2）：固定规则，模糊提示核对，不静默改期限 ---------- */

/**
 * 自然月加法：先夹取目标月合法边界（如 1-31 + 1月 -> 2-28/2-29），不做跨月溢出。
 * 先限定有限安全整数与合法期间边界（0..MAX_PERIOD_MONTHS）再算日期；
 * 非法输入返回 null（含非法 start、超界 months、溢出结果），绝不抛错。
 */
export function addCalendarMonthsClamped(start: string, months: number): string | null {
  if (!Number.isSafeInteger(months) || months < 0 || months > MAX_PERIOD_MONTHS) return null
  const [year, month, day] = start.split('-').map(Number) as [number, number, number]
  if (!Number.isSafeInteger(year) || !Number.isSafeInteger(month) || !Number.isSafeInteger(day)) return null
  if (month < 1 || month > 12 || day < 1 || day > 31) return null
  const shifted = (month - 1) + months
  const targetYear = year + Math.floor(shifted / 12)
  const targetMonth = ((shifted % 12) + 12) % 12
  const daysInTarget = new Date(Date.UTC(targetYear, targetMonth + 1, 0)).getUTCDate()
  const value = new Date(Date.UTC(targetYear, targetMonth, Math.min(day, daysInTarget)))
  if (!Number.isFinite(value.getTime())) return null
  // 防御 Date.UTC 对 0-99 年的世纪重映射与越界年份
  if (value.getUTCFullYear() !== targetYear || value.getUTCMonth() !== targetMonth) return null
  return value.toISOString().slice(0, 10)
}

function inclusiveDays(start: string, end: string): number {
  return Math.round((Date.parse(end + 'T00:00:00Z') - Date.parse(start + 'T00:00:00Z')) / 86400000) + 1
}

export interface RelativePeriodResolution {
  startOn: string | null
  deadline: string | null
  days: number | null
  conflicted: boolean
  vague: boolean
  notes: string[]
}

const VAGUE_TIME_RE = /(?:下|这|本|上)\s*个?\s*(?:月|周|星期|年)(?:底|初|末|中)?|以后|之后|将来|改天|近期|尽快|长期|有空/
const PERIOD_AFTER = '(?!(?:次|[一-鿿]{0,3}次))'

function periodAround(text: string, match: RegExpMatchArray): boolean {
  const index = match.index ?? 0
  const before = text.slice(0, index).match(/[^\s，,。；;：:！!？?]+$/)?.[0] ?? ''
  const after = text.slice(index + match[0].length).match(/^[^\s，,。；;：:！!？?]*/)?.[0] ?? ''
  return new RegExp(UNCERTAIN_HINT).test(before) || new RegExp(UNCERTAIN_HINT).test(after)
}

/** 期限片段左侧紧邻“30到40天/一两个月”这类范围或约数时，一律不猜值。 */
function periodRangeOrApprox(text: string, match: RegExpMatchArray): boolean {
  const index = match.index ?? 0
  const before = text.slice(0, index).match(/[^\s，,。；;：:！!？?]+$/)?.[0] ?? ''
  if (/(?:至|到|－|—|~|-)\s*$/.test(before)) return true
  const numberTail = '(?:\\d+|零|〇|一|壹|二|两|叁|三|四|五|六|七|八|九|十|半)'
  return new RegExp(`^${numberTail}`).test(match[0]) && new RegExp(`${numberTail}$`).test(before)
}

/**
 * 明确相对期限（任务单固定规则）：
 * - “持续N天/周”含开始日：截止 = start + 天数 - 1；
 * - “接下来N个月”自然月半开区间 [start, addCalendarMonthsClamped(start, N))，UI 期限为边界前一天（含末日）；
 * - 超过 366 天返回待补充，不截断；模糊/矛盾表达只提示核对，不强填。
 */
export function resolveRelativePeriods(body: string, today: string, explicitStart: string | null): RelativePeriodResolution {
  const masked = stripDurationFragments(body)
  const candidates = new Map<string, { start: string; deadline: string | null; days: number | null; over: boolean }>()
  let vague = VAGUE_TIME_RE.test(masked)
  let invalid = false
  const considered: Array<[number, number]> = []
  const consider = (match: RegExpMatchArray, months: number, days: number) => {
    const index = match.index ?? 0
    const raw = match[0]
    if (partialNumeralOverlap(masked, index, index + raw.length)) return
    considered.push([index, index + raw.length])
    const beforeRun = masked.slice(0, index).match(/[^\s，,。；;：:！!？?]+$/)?.[0] ?? ''
    if (NEGATIVE_TAIL.test(beforeRun)) { invalid = true; return }
    const count = cnValue(match[1])
    if (count == null || !Number.isSafeInteger(count) || count < 1) { invalid = true; return }
    if (periodAround(masked, match) || periodRangeOrApprox(masked, match)) { vague = true; return }
    const start = explicitStart ?? today
    // 修正2：先限定有限安全整数与合法期间边界，再计算日期；超限/溢出只回待补充，绝不抛给表单。
    if (months > 0) {
      if (!Number.isSafeInteger(months) || months > MAX_PERIOD_MONTHS) {
        candidates.set(`${start}|over`, { start, deadline: null, days: null, over: true })
        return
      }
    } else {
      const spanDays = days * count
      if (!Number.isSafeInteger(spanDays)) { invalid = true; return }
      if (spanDays > 366) {
        candidates.set(`${start}|over:${spanDays}`, { start, deadline: null, days: spanDays, over: true })
        return
      }
    }
    const end = months > 0 ? addCalendarMonthsClamped(start, months) : safePlus(start, days * count - 1)
    const deadline = months > 0 ? (end ? safePlus(end, -1) : null) : end
    if (!deadline) {
      candidates.set(`${start}|over`, { start, deadline: null, days: null, over: true })
      return
    }
    candidates.set(`${start}|${deadline}`, { start, deadline, days: inclusiveDays(start, deadline), over: false })
  }
  for (const match of masked.matchAll(new RegExp(`(?<!每)(?:接下来|未来|今后|计划|打算|持续|共|总共|在|用|花)?\\s*的?\\s*(${CN_NUM_SRC})\\s*个\\s*月${PERIOD_AFTER}`, 'g'))) {
    const count = cnValue(match[1])
    consider(match, Number.isInteger(count) ? (count as number) : 0, 0)
  }
  for (const match of masked.matchAll(new RegExp(`(?<!每)(?:接下来|未来|今后|计划|打算|持续|共|总共)?\\s*的?\\s*([一二两三三四五六七八九十]{1,3})\\s*个?\\s*年${PERIOD_AFTER}`, 'g'))) {
    const count = cnValue(match[1])
    consider(match, Number.isInteger(count) ? (count as number) * 12 : 0, 0)
  }
  for (const match of masked.matchAll(new RegExp(`(?<!每)(?:接下来|未来|今后|计划|打算|持续|共|总共|在|用|花)?\\s*的?\\s*(${CN_NUM_SRC})\\s*个?\\s*(?:天|周|星期|礼拜)(?:内|以内|之内)?${PERIOD_AFTER}`, 'g'))) {
    const unit = match[0].match(/(天|周|星期|礼拜)/)?.[1] ?? '天'
    consider(match, 0, unit === '天' ? 1 : 7)
  }
  // 数字+期间单位未被完整识别（如“一百五十天”“一个半月”）时保持待核对并说明，不猜天数。
  for (const [from, to] of numeralRuns(masked)) {
    if (considered.some(([cs, ce]) => cs <= from && ce >= to)) continue
    if (PERIOD_UNIT_AFTER.test(masked.slice(to))) invalid = true
  }
  const distinct = [...candidates.values()]
  const vagueNotes = vague ? ['另有模糊时间表达，请核对。'] : []
  if (distinct.length > 1) {
    return {
      startOn: null, deadline: null, days: null, conflicted: true, vague,
      notes: ['检测到多个期限表达且不一致，请核对。', ...vagueNotes],
    }
  }
  if (distinct.length === 1) {
    const chosen = distinct[0]!
    if (chosen.over || (chosen.days != null && chosen.days > 366)) {
      return {
        startOn: null, deadline: null, days: chosen.days, conflicted: false, vague,
        notes: ['期限超过366天上限，请手动补充核对。', ...vagueNotes],
      }
    }
    return {
      startOn: chosen.start, deadline: chosen.deadline, days: chosen.days, conflicted: false, vague,
      notes: [`期限（含末日）：${chosen.start} 至 ${chosen.deadline}，共${chosen.days}天，请核对。`, ...vagueNotes],
    }
  }
  if (vague) {
    return { startOn: null, deadline: null, days: null, conflicted: false, vague: true, notes: ['时间表达不明确，请核对期限。'] }
  }
  return {
    startOn: null, deadline: null, days: null, conflicted: false, vague: false,
    notes: invalid ? ['期限数量不明确，请核对。'] : [],
  }
}

export function recognizeGoal(message: string, today: string): RecognizedGoal {
  const raw = message.trim(), notes: string[] = []
  const basis: RecognitionBasis = { message: raw, today }
  if (!raw) return { title: '', successCriteria: '', tasks: [], startOn: null, deadline: null, notes, basis }
  const dates = [...raw.matchAll(datePattern)].map(match => ({ raw: match[0], index: match.index!, value: calendarDate(match[0], Number(today.slice(0, 4))) }))
  let startOn: string | null = null, deadline: string | null = null
  if (dates.length >= 2 && /(?:从|至|到)/.test(raw.slice(0, dates[1]!.index))) {
    startOn = dates[0]!.value; deadline = dates[1]!.value
  } else if (dates.length === 1) {
    const around = raw.slice(Math.max(0, dates[0]!.index - 8), dates[0]!.index + dates[0]!.raw.length + 8)
    if (/(?:开始|起)/.test(around) && !/(?:截止|截至|期限|前|完成)/.test(around)) startOn = dates[0]!.value
    else deadline = dates[0]!.value
  }
  if (dates.some(day => !day.value)) notes.push('有日期无法识别，请核对日期字段。')
  const period = resolveRelativePeriods(raw, today, startOn)
  if (!deadline && period.startOn && period.deadline) {
    startOn ??= period.startOn
    deadline = period.deadline
  }
  if (deadline && period.deadline && period.deadline !== deadline) {
    notes.push('明确日期与相对期限不一致，请核对。')
  }
  notes.push(...period.notes)
  const explicit = raw.match(/(?:完成标准|验收标准|成功条件|要求)(?:是|为|[:：])?\s*([^\n]+)/)
  const body = explicit ? raw.slice(0, explicit.index).trim() : raw
  const bodyMentions = parseDurationMentions(body)
  const dailyScope = resolveScope(bodyMentions, 'daily')
  const weeklyScope = resolveScope(bodyMentions, 'weekly')
  const perItemScope = resolveScope(bodyMentions, 'per_item')
  notes.push(...dailyScope.notes, ...weeklyScope.notes, ...perItemScope.notes)
  const freeUncertain = bodyMentions.filter(item => item.scope === 'free' && item.uncertain)
  if (freeUncertain.some(item => item.uncertain === 'negative')) notes.push('时长为负数或不合法，未自动填写分钟，请核对。')
  if (freeUncertain.some(item => item.uncertain === 'unsupported')) notes.push('时长数值不支持或不合法，未自动填写分钟，请核对。')
  const conflicted = new Set<DurationMention['scope']>()
  if (dailyScope.conflicted) conflicted.add('daily')
  if (weeklyScope.conflicted) conflicted.add('weekly')
  if (perItemScope.conflicted) conflicted.add('per_item')
  const dailyWords = /(?:每天|每日|天天|一天)/.test(body), weeklyWords = /(?:每周|每星期)/.test(body)
  let frequency: GoalFrequency = null
  if (dailyWords && weeklyWords) notes.push('频率表达不一致，请核对。')
  else if (dailyWords || bodyMentions.some(item => item.scope === 'daily')) frequency = 'daily'
  else if (weeklyWords || bodyMentions.some(item => item.scope === 'weekly')) frequency = 'weekly'
  const daily = frequency === 'daily'
  const clauses = body.split(/[，,。；;\n]|(?:然后|接着|最后)|(?<=\S)再(?=[一-鿿])/).map(source => ({ source, title: clean(source) })).filter(item => item.title)
  const meaningful = clauses.filter(item => !pureConstraint.test(item.title))
  const sequence = body.match(/(?:先|然后|再|接着|最后)/)
  const prefix = sequence ? clean(body.slice(0, sequence.index)) : ''
  const selected = sequence ? (prefix && meaningful[0]?.title === prefix ? meaningful.slice(1) : meaningful) : meaningful.slice(0, 1)
  const taskItems = [...new Map(selected.map(item => [item.title, item])).values()]
  const commonMinutes = perItemScope.value
    ?? (taskItems.length === 1 ? (dailyScope.value ?? weeklyScope.value ?? null) : null)
  const tasks = taskItems.map(item => {
    const local = parseDurationMentions(item.source).filter(mention => !conflicted.has(mention.scope))
    const localValues = [...new Set(local.map(mention => mention.minutes).filter((value): value is number => value != null))]
    let minutes: number | null
    if (local.length) {
      minutes = localValues.length === 1 ? localValues[0]! : null
      if (localValues.length > 1) notes.push('任务内时长不一致，请核对。')
    } else {
      minutes = commonMinutes
    }
    return {
      title: item.title.slice(0, 160),
      minutes,
      daily,
      frequency: (daily ? 'daily' : local.some(mention => mention.scope === 'weekly') ? 'weekly' : frequency) as GoalFrequency,
    }
  })
  const title = (meaningful[0]?.title ?? clean(raw)).slice(0, 160)
  const successCriteria = explicit?.[1]?.trim() ?? (daily
    ? '在所选日期范围内，每天完成：' + tasks.map(task => task.title.replace(/^(?:每天|每日)/, '')).join('；')
    : tasks.length ? '完成：' + tasks.map(task => task.title).join('；') : '')
  if (!deadline) notes.push('补充目标期限。')
  if (!tasks.length) notes.push('补充想完成的事情。')
  if (tasks.some(task => task.minutes === null) && !notes.some(note => note.includes('分钟'))) notes.push('补充每项任务的预计分钟。')
  if (sequence) notes.push('已按明确步骤拆分，任务仍可修改。')
  return { title, successCriteria: successCriteria.slice(0, 2000), tasks, startOn, deadline, notes: [...new Set(notes)], frequency, basis }
}
