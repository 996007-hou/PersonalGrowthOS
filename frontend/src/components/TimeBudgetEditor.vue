<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { CapacityDay } from '../api'
import { applyBatch, expandTemplate, unknownDates, weekdayOf, type WeeklyTemplate } from '../time-budget-template'
import { formatDuration } from '../time-units'
import DurationInput from './DurationInput.vue'

/* 保留既有契约：modelValue/startOn/endOn/confirmedDays/disabled + update:modelValue/validity。
   外发 CapacityDay 仍为合法整数分钟；内部未知值留空（null），不冒充 0/60/90。
   这里设置的是所有目标共享的每日可用时间，与目标的任务估时（目标每天需要多少）分开。 */
const props = withDefaults(defineProps<{
  modelValue: CapacityDay[]
  startOn: string
  endOn: string
  confirmedDays?: CapacityDay[]
  disabled?: boolean
}>(), { confirmedDays: () => [], disabled: false })
const emit = defineEmits<{
  'update:modelValue': [days: CapacityDay[]]
  validity: [valid: boolean]
}>()
const labels = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
/* 不预填 60/90 等无依据兜底：未知就是“待设置”；仅从已带入的 modelValue/已确认预算取真实值。 */
const weekly = ref<(number | null)[]>([null, null, null, null, null, null, null])
const overrides = ref<Record<string, number>>({})
const selectedWeekdays = ref<number[]>([])
const batchMinutes = ref<number | null>(null)
const batchHint = ref('')
const weeklyValidity = ref(Array<boolean>(7).fill(true)), batchValid = ref(true), exceptionValid = ref(true)
const exceptionDate = ref(props.startOn), exceptionMinutes = ref<number | null>(null), exceptionError = ref('')
function dateStamp(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return NaN
  const stamp = Date.parse(`${value}T00:00:00Z`)
  return Number.isFinite(stamp) && new Date(stamp).toISOString().slice(0, 10) === value ? stamp : NaN
}
function weekday(value: string) { return weekdayOf(value) }
function validMinutes(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 && value <= 1440
}
const weekdayCounts = Array.from({ length: 7 }, () => new Map<number, number>())
for (const day of props.modelValue) {
  const index = weekday(day.local_date)
  if (Number.isFinite(index)) {
    const counts = weekdayCounts[index]!
    counts.set(day.available_minutes, (counts.get(day.available_minutes) ?? 0) + 1)
  }
}
for (const [index, counts] of weekdayCounts.entries()) {
  const mostCommon = [...counts].sort((a, b) => b[1] - a[1])[0]
  if (mostCommon) weekly.value[index] = mostCommon[0]
}
for (const day of props.modelValue) {
  const value = weekly.value[weekday(day.local_date)]
  if (value !== day.available_minutes) overrides.value[day.local_date] = day.available_minutes
}
const rangeError = computed(() => {
  const count = (dateStamp(props.endOn) - dateStamp(props.startOn)) / 86400000 + 1
  if (!Number.isInteger(count) || count < 1 || count > 366) return '请设置开始日期到期限之间的 1–366 天。'
  return weekly.value.every(value => value === null || validMinutes(value)) ? '' : '每周时间请填写 0–1440 之间的整数分钟。'
})
const dates = computed(() => {
  if (rangeError.value) return []
  const first = dateStamp(props.startOn), count = (dateStamp(props.endOn) - first) / 86400000 + 1
  return Array.from({ length: count }, (_, i) => new Date(first + i * 86400000).toISOString().slice(0, 10))
})
const confirmed = computed(() => new Map(props.confirmedDays.map(day => [day.local_date, day.available_minutes])))
const template = computed<WeeklyTemplate>(() => ({ weekly: weekly.value, overrides: overrides.value, confirmed: confirmed.value }))
/* 旧预算不覆盖：已确认日期预算永远优先于模板/例外；未知日期不外发。 */
const expanded = computed<CapacityDay[]>(() => expandTemplate(dates.value, template.value))
const unknown = computed(() => unknownDates(dates.value, template.value))
const valid = computed(() => !rangeError.value && unknown.value.length === 0 && weeklyValidity.value.every(Boolean))
const confirmedCount = computed(() => dates.value.filter(date => confirmed.value.has(date)).length)
const confirmedSummary = computed(() => {
  const days = dates.value.filter(date => confirmed.value.has(date))
  if (!days.length) return null
  const total = days.reduce((sum, date) => sum + confirmed.value.get(date)!, 0)
  const rest = days.filter(date => confirmed.value.get(date) === 0).length
  return { count: days.length, from: days[0]!, until: days[days.length - 1]!, total, rest }
})
const exceptionDays = computed(() => Object.entries(overrides.value)
  .filter(([date]) => dates.value.includes(date) && !confirmed.value.has(date))
  .sort(([a], [b]) => a.localeCompare(b)))
watch(expanded, value => { emit('update:modelValue', value) }, { immediate: true })
watch(valid, value => emit('validity', value), { immediate: true })
watch(dates, value => {
  if (value.length && !value.includes(exceptionDate.value)) exceptionDate.value = value[0]!
})
function applyBatchToSelected() {
  if (!batchValid.value || !selectedWeekdays.value.length || batchMinutes.value === null) return
  weekly.value = applyBatch(weekly.value, selectedWeekdays.value, batchMinutes.value)
  batchHint.value = `已把 ${formatDuration(batchMinutes.value)} 设为 ${selectedWeekdays.value.map(index => labels[index]).join('、')} 的每日上限。已确认的日期预算不受影响。`
}
function weekdayHasConfirmed(index: number) {
  return dates.value.some(date => weekday(date) === index && confirmed.value.has(date))
}
function weeklyState(index: number) {
  const value = weekly.value[index]
  if (value === null) return '待设置'
  if (value === 0) return '0 分钟 · 不安排'
  return formatDuration(value)
}
function addException() {
  exceptionError.value = ''
  if (!exceptionValid.value) { exceptionError.value = '请先修正例外日期的时长。'; return }
  if (!dates.value.includes(exceptionDate.value)) { exceptionError.value = '例外日期需要在本次安排范围内。'; return }
  if (exceptionMinutes.value === null || !validMinutes(exceptionMinutes.value)) { exceptionError.value = '请填写 0–1440 之间的整数分钟；留空表示尚未设置。'; return }
  if (confirmed.value.has(exceptionDate.value)) { exceptionError.value = '这一天的共享预算已确认，请通过后续计划调整流程修改。'; return }
  overrides.value = { ...overrides.value, [exceptionDate.value]: exceptionMinutes.value }
  exceptionMinutes.value = null
}
function removeException(date: string) {
  const copy = { ...overrides.value }; delete copy[date]; overrides.value = copy
}
</script>

<template>
  <fieldset class="time-budget-editor">
    <legend>每周净时间模板</legend>
    <p class="muted small">这是<b>所有目标共享</b>的每日可用时间：固定安排之外你能投入成长任务的净时间。目标每天需要多少时间由该目标的任务估时决定，两者分开填写。未知的星期保持“待设置”，不代填分钟；明确的 0 表示当天不安排。</p>

    <div v-if="confirmedSummary" class="confirmed-summary" role="status">
      <strong>已确认的共享可用时间（不用重复填写）</strong>
      <p>{{ confirmedSummary.from }} 至 {{ confirmedSummary.until }} · {{ confirmedSummary.count }} 天 · 合计 {{ confirmedSummary.total }} 分钟<span v-if="confirmedSummary.rest"> · 其中 {{ confirmedSummary.rest }} 天明确为 0（不安排）</span></p>
      <p class="muted small">已确认日期的预算保持原值，下方模板与例外不会覆盖它们。需求差额在计划预览中显示，不会偷偷缩短任务或增加预算。</p>
    </div>
    <p v-else class="muted small">还没有已确认的共享可用时间：下方模板会在确认计划后保存为日期预算。</p>

    <details class="budget-template-details" :open="!confirmedSummary"><summary>{{ confirmedSummary ? '需要时再调整可用时间' : '设置每周可用时间' }}</summary>
    <div class="weekday-batch">
      <div class="weekday-picker" role="group" aria-label="选择星期批量设置">
        <span class="picker-label">选择星期</span>
        <div class="picker-days">
          <label v-for="(label, index) in labels" :key="label" class="day-check">
            <input v-model="selectedWeekdays" type="checkbox" :value="index" :disabled="disabled">{{ label }}
          </label>
        </div>
        <div class="picker-shortcuts">
          <button type="button" :disabled="disabled" @click="selectedWeekdays = [0, 1, 2, 3, 4]">工作日</button>
          <button type="button" :disabled="disabled" @click="selectedWeekdays = [5, 6]">周末</button>
          <button type="button" :disabled="disabled" @click="selectedWeekdays = [0, 1, 2, 3, 4, 5, 6]">全选</button>
          <button type="button" class="text-button" :disabled="disabled" @click="selectedWeekdays = []">清空</button>
        </div>
      </div>
      <div class="batch-fields">
        <label class="batch-field"><span>批量每日上限</span>
          <DurationInput v-model="batchMinutes" :allow-zero="true" :max-minutes="1440" :disabled="disabled" aria-label="批量每日上限" @validity="batchValid=$event" />
        </label>
        <button type="button" class="apply-batch" :disabled="disabled || !selectedWeekdays.length || batchMinutes === null" @click="applyBatchToSelected">应用到所选星期</button>
        <p v-if="batchHint" class="muted small batch-hint" role="status">{{ batchHint }}</p>
      </div>
    </div>

    <details class="weekly-details"><summary>逐日查看与调整</summary><div class="weekly-grid">
      <div v-for="(label, index) in labels" :key="label" class="weekly-row">
        <span class="weekly-label">{{ label }}</span>
        <DurationInput v-model="weekly[index]" :allow-zero="true" :max-minutes="1440" :disabled="disabled" :aria-label="`${label}净可用时间`" @validity="weeklyValidity[index]=$event" />
        <span class="weekly-state">{{ weekdayHasConfirmed(index) ? '已确认预算优先 · ' + weeklyState(index) : weeklyState(index) }}</span>
      </div>
    </div>

    </details></details>
    <p v-if="rangeError" class="inline-error" role="alert">{{ rangeError }}</p>
    <template v-else>
      <p class="budget-range" aria-live="polite">{{ startOn }} 至 {{ endOn }} · 自动展开 {{ expanded.length }} 天<span v-if="confirmedCount"> · 保留 {{ confirmedCount }} 天已确认预算</span><span v-if="unknown.length"> · {{ unknown.length }} 天待设置</span></p>
      <p v-if="unknown.length" class="inline-error" role="alert">还有 {{ unknown.length }} 天可用时间待设置：可上方批量选择星期一次设置，或逐日填写；0 表示当天不安排。</p>
    </template>

    <details class="date-exceptions">
      <summary>调整个别日期<span v-if="exceptionDays.length">（{{ exceptionDays.length }} 天）</span></summary>
      <p class="muted small">考试、出差或疲劳时，只改那一天。填 0 表示当天不安排成长任务。少量日期例外，不影响每周模板。</p>
      <div class="exception-entry">
        <label>例外日期<input v-model="exceptionDate" type="date" :min="startOn" :max="endOn" :disabled="disabled" /></label>
        <label class="exception-minutes">当天净可用
          <DurationInput v-model="exceptionMinutes" :allow-zero="true" :max-minutes="1440" :disabled="disabled" aria-label="例外日期净可用时间" @validity="exceptionValid=$event" />
        </label>
        <button type="button" :disabled="disabled || !!rangeError" @click="addException">添加日期例外</button>
      </div>
      <p v-if="exceptionError" class="inline-error" role="alert">{{ exceptionError }}</p>
      <ul v-if="exceptionDays.length" class="exception-list">
        <li v-for="[date, minutes] in exceptionDays" :key="date"><span>{{ date }}</span><span>{{ minutes }} 分钟</span><button type="button" :disabled="disabled" :aria-label="`移除 ${date} 日期例外`" @click="removeException(date)">移除</button></li>
      </ul>
    </details>
    <details class="expanded-budget">
      <summary>查看展开后的每日预算</summary>
      <div class="capacity-list"><div v-for="day in expanded" :key="day.local_date" class="capacity-day"><span>{{ day.local_date }}</span><span>{{ day.available_minutes }} 分钟<span v-if="confirmed.has(day.local_date)" class="confirmed-label"> · 已确认</span></span></div><p v-for="date in unknown" :key="date" class="capacity-day"><span>{{ date }}</span><span>待设置</span></p></div>
    </details>
    <p class="muted small budget-note">模板用于本次预览。确认计划后保存日期预算；已有预算保持原值，模板和例外不会覆盖已确认的日期预算。按课程与投入窗口计算预算，可在日程的“调整安排”预览。</p>
  </fieldset>
</template>

<style scoped>
/* 新批量控件与对齐网格自持样式（style.css 为 D 组全局样式，本组件不改它） */
.weekday-batch { margin-top: 16px; padding: 14px 16px; background: var(--canvas-sunken); border-radius: 10px; }
.weekday-picker { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 16px; }
.picker-label { font-size: 13px; color: var(--muted); }
.picker-days { display: flex; flex-wrap: wrap; gap: 8px 14px; }
.picker-days .day-check { display: inline-flex; align-items: center; gap: 6px; margin: 0; font-size: 13px; }
.picker-days input { width: 16px; min-height: 16px; accent-color: var(--accent); }
.picker-shortcuts { display: flex; flex-wrap: wrap; gap: 8px; }
.picker-shortcuts button { min-height: 34px; padding: 6px 12px; font-size: 12.5px; }
.batch-fields { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 12px 16px; margin-top: 12px; }
.batch-field { display: flex; flex-direction: column; gap: 6px; margin: 0; font-size: 13px; }
.batch-fields .apply-batch { min-height: 38px; padding: 8px 14px; }
.batch-hint { width: 100%; margin: 0; }
.confirmed-summary { margin-top: 14px; padding: 12px 14px; background: var(--accent-soft); border: 1px solid var(--accent-line); border-radius: 10px; font-size: 13px; }
.confirmed-summary strong { display: block; font-size: 13px; }
.confirmed-summary p { margin: 6px 0 0; }
.weekly-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 24px; margin-top: 18px; }
.weekly-row { display: grid; grid-template-columns: 52px minmax(0, 1fr); grid-template-areas: 'label input' 'state state'; gap: 6px 12px; align-items: center; padding: 10px 12px; border: 1px solid var(--line); border-radius: 10px; background: var(--surface); }
.weekly-label { grid-area: label; font-size: 13px; font-weight: 600; }
.weekly-row :deep(.duration-input) { grid-area: input; }
.weekly-state { grid-area: state; color: var(--muted); font-size: 11.5px; }
.exception-entry .exception-minutes { display: flex; flex-direction: column; gap: 6px; }
.exception-list li { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 12px; align-items: center; }
@media (max-width: 1024px) { .weekly-grid { grid-template-columns: minmax(0, 1fr); } }
@media (max-width: 720px) {
  .weekday-picker { flex-direction: column; align-items: flex-start; }
  .batch-fields { flex-direction: column; align-items: stretch; }
  .batch-fields .apply-batch { width: 100%; }
}
</style>
