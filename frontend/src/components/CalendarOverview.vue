<script setup lang="ts">
import { computed, nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import type { SavedPlan } from '../api'
import type { DailyDraft, DailyProposal } from '../daily-api'
import type { CalendarDay, TimeProfile, TimeRule } from '../time-api'
import { datesBetween, plusDate } from '../calendar-plan'
import { suggestPracticeSlots } from '../weekly-slots'
import WeekCalendar from './WeekCalendar.vue'
import DailyPlanReview from './DailyPlanReview.vue'
import DayBudgetSummary from './DayBudgetSummary.vue'


const props = defineProps<{
  calendar: CalendarDay[]; selected: string; today: string; busy: boolean;
  hasTaskDates: boolean; inactive: TimeRule[]; plans: SavedPlan[]; profile: TimeProfile | null
  dailyProposal: DailyProposal | null; dailyStale: boolean
}>()
const emit = defineEmits<{
  select: [day: string]; jump: [offset: number]; locate: []; go: [day: string]; newGoal: [];
  task: [id: string, status: 'done' | 'todo']
  prepareDaily: [draft: DailyDraft]; confirmDaily: []; rejectDaily: []; invalidateDaily: []
  openGoals: []; openTime: []; openAdjust: []
}>()
const weekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
const dateLabel = new Intl.DateTimeFormat('zh-CN', { month: 'long', day: 'numeric', weekday: 'long', timeZone: 'UTC' })
const shortDate = (value: string) => Number(value.slice(5, 7)) + '月' + Number(value.slice(8)) + '日'
const label = (value: string) => dateLabel.format(new Date(value + 'T00:00:00Z'))
const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
const pending = (day: CalendarDay) => day.tasks.filter(task => task.status !== 'done' && task.status !== 'dropped').length
const planned = (day: CalendarDay) => day.tasks.reduce((sum, task) => sum + task.planned_minutes, 0)
const openTasks = (day: CalendarDay) => day.tasks.filter(task => task.status !== 'dropped')
const day = computed(() => props.calendar.find(item => item.local_date === props.selected))
const title = computed(() => props.calendar.length ? shortDate(props.calendar[0]!.local_date) + ' — ' + shortDate(props.calendar.at(-1)!.local_date) : '本周安排')

/* 标题只在所选日就是今天时称「今天」，其余日期显示实际日期，不冒充今天。 */
const isToday = computed(() => props.selected === props.today)
const headingNote = computed(() => isToday.value ? '' : '所选日期')
/* 摘要只从当前所选日的真实任务计算；未知钟点保留待核对，不推导空闲时间。 */
const dayTaskCount = computed(() => day.value ? openTasks(day.value).length : 0)
const dayPendingCount = computed(() => day.value ? pending(day.value) : 0)
const dayPlannedMinutes = computed(() => day.value ? planned(day.value) : 0)
const daySummary = computed(() => {
  if (!day.value) return '正在读取这一天…'
  if (!dayTaskCount.value) return '这一天没有已保存的目标任务。'
  if (!dayPendingCount.value) return `已保存 ${dayTaskCount.value} 项任务，全部已完成。`
  return `${dayPendingCount.value} 项待办 · 计划 ${dayPlannedMinutes.value} 分钟`
})
const singlePlans = computed(() => props.plans.filter(plan => plan.goal.status === 'active' && plan.tasks.filter(task => task.status !== 'dropped').length === 1 && plan.tasks.some(task => task.status === 'todo' && task.task_type !== 'daily_practice' && !task.depends_on.length) && plan.current_plan.snapshot.allocations.every(item => !item.locked)))
const previewGoalId = ref(''), previewFrom = ref(''), previewUntil = ref(''), previewMinutes = ref(0)
const previewPlan = computed(() => props.plans.find(plan => plan.goal.id === previewGoalId.value))
const previewTask = computed(() => previewPlan.value?.tasks.find(task => task.status !== 'dropped'))
const previewError = computed(() => {
  if (!previewPlan.value) return ''
  if (!datesBetween(previewFrom.value, previewUntil.value, 100).length) return '请填写 1–100 天的有效日期范围。'
  if (previewUntil.value > previewPlan.value.goal.deadline) return '结束日期不能超过已确认期限 ' + previewPlan.value.goal.deadline + '。'
  if (!Number.isInteger(previewMinutes.value) || previewMinutes.value < 1 || previewMinutes.value > 1440) return '每次练习请填写 1–1440 的整数分钟。'
  return ''
})
const previewDates = computed(() => previewPlan.value && !previewError.value ? datesBetween(previewFrom.value, previewUntil.value, 100) : [])
const previewMap = computed(() => new Set(previewDates.value))
const slotChoices = ref<Record<string, number>>({})
const weeklySuggestions = computed(() => new Map(props.calendar.filter(item => previewMap.value.has(item.local_date)).map(item => [item.local_date, suggestPracticeSlots(item, previewMinutes.value, previewGoalId.value, props.profile)])))
const selectedSuggestions = computed(() => weeklySuggestions.value.get(props.selected))
const reviewedDays = computed(() => new Map(!props.dailyStale ? props.dailyProposal?.options[0]?.impact.days.map(item => [item.local_date, item]) : []))
function chosenSlot(date: string) {
  const reviewed = reviewedDays.value.get(date)
  if (reviewed?.start_minute !== null && reviewed?.start_minute !== undefined) return { start: reviewed.start_minute, end: reviewed.end_minute!, gap_start: reviewed.gap_start!, gap_end: reviewed.gap_end! }
  const slots = weeklySuggestions.value.get(date)?.slots ?? []
  return slots.find(slot => slot.start === slotChoices.value[date]) ?? slots[0]
}
watch(() => [previewGoalId.value, previewFrom.value, previewUntil.value, previewMinutes.value, props.profile, previewPlan.value?.revision], () => { slotChoices.value = {}; emit('invalidateDaily') })
watch(() => previewPlan.value?.current_plan.id, (value, previous) => { if (previous && value && value !== previous) previewGoalId.value = '' })
watch(() => props.dailyProposal?.id, async value => {
  if (value) { await nextTick(); const heading = document.getElementById('daily-save-title'); heading?.scrollIntoView({ block: 'start' }); heading?.focus({ preventScroll: true }) }
})
function chooseSlot(date: string, start: number) { slotChoices.value[date] = start; emit('invalidateDaily') }
function prepareDaily() {
  if (previewError.value || !previewPlan.value) return
  emit('prepareDaily', { goal_id: previewGoalId.value, from_date: previewFrom.value, until_date: previewUntil.value, practice_minutes: previewMinutes.value,
    preferred_slots: Object.entries(slotChoices.value).filter(([date]) => previewMap.value.has(date)).sort(([a], [b]) => a.localeCompare(b)).map(([local_date, start_minute]) => ({ local_date, start_minute })) })
}
function openPreview(plan: SavedPlan) {
  const dates = plan.current_plan.snapshot.availability_days?.map(item => item.local_date) ?? plan.current_plan.snapshot.allocations.map(item => item.local_date)
  previewFrom.value = [...dates].sort()[0] ?? props.today
  previewUntil.value = plan.goal.deadline
  previewMinutes.value = plan.tasks.find(task => task.status !== 'dropped')?.estimated_minutes ?? 0
  previewGoalId.value = plan.goal.id
  emit('go', previewFrom.value)
}
const savedPreviewDays = computed(() => new Set(previewPlan.value?.current_plan.snapshot.allocations.map(item => item.local_date)).size)
const savedPreviewMinutes = computed(() => previewPlan.value?.current_plan.snapshot.allocations.reduce((sum, item) => sum + item.planned_minutes, 0) ?? 0)
const board = ref<HTMLElement | null>(null)
const calendarBoard = ref<HTMLElement | null>(null)
async function keepSelectedDateVisible() {
  await nextTick()
  if (!matchMedia('(max-width:800px)').matches) return
  const scroll = calendarBoard.value, button = board.value?.querySelector<HTMLElement>(`[data-date="${props.selected}"]`)
  if (scroll && button) scroll.scrollLeft += button.getBoundingClientRect().left-scroll.getBoundingClientRect().left-scroll.clientWidth/2+button.clientWidth/2
}
watch(() => [props.selected,props.calendar.length,props.busy], keepSelectedDateVisible, {flush:'post'})
onMounted(() => { void keepSelectedDateVisible(); window.addEventListener('resize',keepSelectedDateVisible) })
onBeforeUnmount(() => window.removeEventListener('resize',keepSelectedDateVisible))
async function moveFocus(event: KeyboardEvent, date: string) {
  const offsets: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1 }
  const target = event.key === 'Home' ? props.calendar[0]?.local_date : event.key === 'End' ? props.calendar.at(-1)?.local_date : event.key in offsets ? plusDate(date, offsets[event.key]!) : ''
  if (!target || !props.calendar.some(item => item.local_date === target)) return
  event.preventDefault(); emit('select', target)
  await nextTick()
  board.value?.querySelector<HTMLButtonElement>('button[data-date="' + target + '"]')?.focus()
}
function dateJump(event: Event) { const value = (event.target as HTMLInputElement).value; if (/^\d{4}-\d{2}-\d{2}$/.test(value)) emit('go', value) }
let focusAfterLoad = false
async function focusDay() {
  await nextTick()
  const heading = document.getElementById('selected-day-title')
  heading?.scrollIntoView({ block: 'start' }); heading?.focus({ preventScroll: true })
}
function viewDraftDay(date: string) {
  if (props.calendar.some(item => item.local_date === date)) { emit('select', date); void focusDay() }
  else { focusAfterLoad = true; emit('go', date) }
}
watch(() => props.busy, value => { if (!value && focusAfterLoad) { focusAfterLoad = false; void focusDay() } })
function draftTiming(date: string) {
  const suggestion = weeklySuggestions.value.get(date), slot = chosenSlot(date)
  if (slot) return clock(slot.start) + '–' + clock(slot.end)
  if (suggestion?.state === 'full') return '需核对当天时间'
  return '时段待核对'
}
const directionContract = '<!-- THESIS: 看清七天真实时段，点击安排查看并明确完成。 OWN-WORLD: 用户更正为B澄空周历，瓷白、湖蓝、水流环带、顶部文字导航。 STORY: 周范围与操作→七列日期/小时网格→所选安排详情→独立待核对任务。 FIRST VIEWPORT: 桌面七列周历及待核对任务，窄屏仅周历内部横向滚动，业务页面单列。 FORM: USER-PINNED:B-chengkong，唯一参照B-chengkong.png；固定日程只读，未知时刻不补，所有写入保留确认。 -->'
</script>

<template>
  <div hidden v-html="directionContract"></div>

  <div class="calendar-notices">
    <div v-if="previewPlan" class="draft-banner" role="status">
      <div><strong>{{ previewPlan.goal.title }} · 每天 {{ previewMinutes }} 分钟</strong><span v-if="!previewError">{{ shortDate(previewFrom) }}至{{ shortDate(previewUntil) }} · {{ previewDates.length }} 天 · 预览中，尚未保存</span><span v-else>草案范围待检查，请打开下方详情修改。</span></div>
      <div class="draft-actions"><button v-if="!dailyProposal || dailyStale" class="primary" :disabled="busy || !!previewError" @click="prepareDaily">{{ dailyProposal ? '重新生成保存预览' : '生成保存预览' }}</button><button class="text-button" :disabled="busy || !!dailyProposal" @click="previewGoalId = ''">关闭草案</button></div>
    </div>
    <div v-if="dailyProposal && dailyStale" class="preview-stale" role="status"><p>草案已修改，请重新生成保存预览后确认。</p><button :disabled="busy" @click="emit('rejectDaily')">放弃保存预览</button></div>
  </div>

  <div class="day-masthead">
    <div class="day-masthead-title">
      <span class="day-date-number" aria-hidden="true">{{ Number(selected.slice(8)) }}</span><div class="day-date-copy">
      <h1 id="selected-day-title" tabindex="-1" :aria-label="'这一周，安排清楚。所选日期：'+label(selected)">这一周，安排清楚。</h1><span class="day-masthead-date">{{ selected.replaceAll('-', ' / ') }}{{ isToday ? ' · 今天' : '' }}</span>
      <p class="day-masthead-sub"><span v-if="headingNote" class="muted">{{ headingNote }} · </span>{{ daySummary }}</p>
      </div>
    </div>
    <div class="day-masthead-actions">
      <slot name="masthead-tools"></slot>
      <button class="primary" @click="emit('newGoal')">新建目标</button>
    </div>
  </div>

  <section ref="calendarBoard" class="calendar-board" aria-label="一周日期">
    <div class="calendar-toolbar">
      <h2 id="week-calendar-title" tabindex="-1">{{ title }}<span v-if="calendar[0]"> · {{ calendar[0].local_date.slice(0, 4) }} 年</span></h2>
      <div class="range-controls"><button aria-label="上一周" :disabled="busy" @click="emit('jump', -1)">‹</button><button :disabled="busy" @click="emit('go', today)">今天</button><button aria-label="下一周" :disabled="busy" @click="emit('jump', 1)">›</button></div>
    </div>
    <div ref="board" class="week-overview" aria-label="七天日期，方向键选择日期">
      <button v-for="(item,index) in calendar" :key="item.local_date" class="week-column" :class="{ selected: selected === item.local_date, 'has-draft': previewMap.has(item.local_date) }" :data-date="item.local_date" :aria-label="item.local_date + '，' + item.tasks.length + ' 项已保存任务，' + item.events.length + ' 项固定日程' + (item.tasks.length && !pending(item) ? '，任务已完成' : '') + (previewMap.has(item.local_date) ? '，练习候选 ' + previewMinutes + ' 分钟，' + draftTiming(item.local_date) : '')" :aria-pressed="selected === item.local_date" :aria-current="item.local_date === today ? 'date' : undefined" :disabled="busy" @click="emit('select', item.local_date)" @keydown="moveFocus($event,item.local_date)">
        <span class="week-date-heading"><span>{{ weekdays[index] }}<small v-if="item.local_date === today">今天</small></span><strong>{{ shortDate(item.local_date) }}</strong></span>
        <span class="week-count">{{ item.tasks.length ? (pending(item) ? pending(item) + ' 待办' : '已完成') : item.events.length ? item.events.length + ' 日程' : item.coverage_known ? '' : '待核对' }}</span>
        <span v-if="previewMap.has(item.local_date)" class="week-practice"><strong>练习 {{ previewMinutes }} 分钟</strong><small>{{ draftTiming(item.local_date) }}</small></span>
      </button>
    </div>
    <WeekCalendar :calendar="calendar" :selected="selected" :busy="busy || !!dailyProposal" @select="date=>emit('select',date)" @task="(id,status)=>emit('task',id,status)" />
    <details class="calendar-tools">
      <summary>跳到日期 · 图例与说明</summary>
      <div class="calendar-options">
        <div class="calendar-legend"><span><i class="task-dot"></i>已保存任务</span><span><i class="event-dot"></i>固定日程</span><span v-if="previewPlan"><i class="draft-dot"></i>练习候选</span></div>
        <label class="date-jump">跳到日期<input type="date" :value="selected" :disabled="busy" @change="dateJump"></label>
      </div>
      <p class="calendar-footnote">点击日期核对完整内容。{{ previewPlan ? '练习时间为候选，确认保存后应用。' : '已保存任务可在当天分别完成。' }}</p>
    </details>
  </section>


  <div v-if="previewMap.has(selected) || day?.budget" class="day-agenda-wrap">
    <section class="day-agenda" aria-label="所选日完整安排">
      <div class="day-content">
        <div class="day-tasks-column">
          <section v-if="previewMap.has(selected)" class="draft-agenda" aria-labelledby="practice-slots-title"><div class="agenda-section-heading"><h3 id="practice-slots-title">练习空档 · {{ previewMinutes }} 分钟</h3><span>尚未保存</span></div><strong class="practice-task-title">{{ previewTask?.title }}</strong>
            <template v-if="chosenSlot(selected)">
              <p class="practice-time">{{ draftTiming(selected) }}</p>
              <p class="gap-explanation">日程空档 {{ clock(chosenSlot(selected)!.gap_start) }}–{{ clock(chosenSlot(selected)!.gap_end) }}</p>
              <fieldset class="slot-choices"><legend>换一个候选时间</legend><label v-for="slot in selectedSuggestions?.slots" :key="slot.start"><input type="radio" name="practice-time" :value="slot.start" :checked="chosenSlot(selected)?.start===slot.start" :disabled="busy" @change="chooseSlot(selected,slot.start)"><span>{{ clock(slot.start) }}–{{ clock(slot.end) }}</span></label></fieldset>
            </template>
            <p v-else class="slot-note">{{ selectedSuggestions?.state==='full' ? '已保存日程或投入窗口中没有足够的连续空档，可核对当天规则并调整时间。' : '当天课表还未覆盖，先保留完整练习，具体时段待核对。' }}</p>
            <p v-if="selectedSuggestions?.reserved_minutes" class="slot-note">其他目标另需 {{ selectedSuggestions.reserved_minutes }} 分钟，具体钟点需要一并核对。</p>
            <p class="slot-note">按已保存日程寻找空档，旧分钟预算仅作参考。实际休息仍可在时间来源中安排。</p>
          </section>
        </div>
        <section class="day-secondary">
          <DayBudgetSummary v-if="day?.budget" :budget="day.budget" />
        </section>
      </div>
    </section>


  </div>

  <p v-for="rule in inactive" :key="rule.rule_key" class="inactive-note">{{ rule.title }}：非本周，不计占用。</p>

  <section v-if="singlePlans.length && !previewPlan" class="plan-explanation" aria-label="每日练习预览入口">
    <div><strong>把每日练习放进这一周</strong><p>按课程与固定日程寻找空档，保留每次完整练习。</p></div>
    <div class="preview-entry"><button v-for="plan in singlePlans" :key="plan.goal.id" :disabled="busy" @click="openPreview(plan)">预览每日练习<span v-if="singlePlans.length > 1"> · {{ plan.goal.title }}</span></button></div>
  </section>

  <DailyPlanReview v-if="dailyProposal && !dailyStale" :proposal="dailyProposal" :busy="busy" @confirm="emit('confirmDaily')" @reject="emit('rejectDaily')" />

  <details v-if="previewPlan" class="daily-preview">
    <summary>每日练习草案 · {{ previewError ? '输入待检查' : previewDates.length + ' 天 · 共 ' + previewDates.length*previewMinutes + ' 分钟' }}</summary>
    <div class="daily-preview-heading"><h2>每日练习预览</h2><p>原计划 {{ savedPreviewDays }} 天、{{ savedPreviewMinutes }} 分钟；每日草案尚未应用。</p></div>
    <div class="daily-preview-fields"><label>开始日期<input v-model="previewFrom" type="date" :disabled="busy"></label><label>结束日期<input v-model="previewUntil" type="date" :max="previewPlan.goal.deadline" :disabled="busy"></label><label>每次练习（分钟）<input v-model.number="previewMinutes" type="number" min="1" max="1440" step="1" :disabled="busy"></label></div>
    <p v-if="previewError" class="inline-error" role="alert">{{ previewError }}</p>
    <div v-if="!previewError" class="daily-preview-table"><div class="daily-check-heading"><span>日期</span><span>练习</span><span>候选时间</span><span>查看</span></div><div v-for="date in previewDates" :key="date" class="daily-check-row"><span>{{ date }}</span><span>{{ previewMinutes }} 分钟</span><span>{{ draftTiming(date) }}</span><button class="text-button" :disabled="busy" :aria-label="'查看 '+date+' 当天安排'" @click="viewDraftDay(date)">当天</button></div></div>
    <p class="preview-boundary">保留目标期限与每次完整练习。点击“生成保存预览”核对任务、预算和钟点；确认前原目标、完成状态和已保存版本未改变。</p>
  </details>
</template>

<style scoped src="../calendar-overview.css"></style>
