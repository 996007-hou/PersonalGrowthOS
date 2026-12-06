<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { SavedPlan } from '../api'
import { mondayOf, plusDate } from '../calendar-plan'
import TaskStatusControl from './TaskStatusControl.vue'
const props = defineProps<{ plan: SavedPlan; disabled: boolean; today: string; locate?: string }>()
const emit = defineEmits<{ change: [id: string, status: 'done' | 'todo'] }>()
const tasks = computed(() => props.plan.tasks.filter(task => task.status !== 'dropped'))
const done = computed(() => tasks.value.filter(task => task.status === 'done').length)
const dates = computed(() => [...new Set(props.plan.current_plan.snapshot.allocations.filter(item => tasks.value.some(task => task.id === item.task_id)).map(item => item.local_date))].sort())
const first = computed(() => mondayOf(dates.value[0] ?? props.today))
const pages = computed(() => Math.max(1, Math.ceil((Date.parse((dates.value.at(-1) ?? props.today) + 'T00:00:00Z') - Date.parse(first.value + 'T00:00:00Z') + 86400000) / (7 * 86400000))))
const page = ref(0), selectedDay = ref(''), all = ref(false), taskPage = ref(0)
const days = computed(() => Array.from({ length: 7 }, (_, index) => {
  const date = plusDate(first.value, page.value * 7 + index)
  const ids = new Set(props.plan.current_plan.snapshot.allocations.filter(item => item.local_date === date).map(item => item.task_id))
  const items = tasks.value.filter(task => ids.has(task.id))
  return { date, items, total: items.length, done: items.filter(task => task.status === 'done').length }
}))
const maximum = computed(() => Math.max(1, ...days.value.map(day => day.total)))
const selected = computed(() => days.value.find(day => day.date === selectedDay.value))
const matchingTasks = computed(() => all.value ? tasks.value : selected.value?.items ?? [])
const visibleTasks = computed(() => matchingTasks.value.slice(taskPage.value * 7, taskPage.value * 7 + 7))
const taskPages = computed(() => Math.max(1, Math.ceil(matchingTasks.value.length / 7)))
const short = (day: string) => Number(day.slice(5, 7)) + '/' + Number(day.slice(8))
function move(offset: number) { page.value += offset; selectedDay.value = days.value.find(day => day.total)?.date ?? days.value[0]!.date; taskPage.value=0 }
watch(() => props.plan.goal.id, () => {
  const target = dates.value.includes(props.today) ? props.today : dates.value.find(day => props.plan.current_plan.snapshot.allocations.some(item => item.local_date === day && tasks.value.some(task => task.id === item.task_id && task.status !== 'done'))) ?? dates.value[0] ?? props.today
  page.value = Math.max(0, Math.floor((Date.parse(target + 'T00:00:00Z') - Date.parse(first.value + 'T00:00:00Z')) / (7 * 86400000)))
  selectedDay.value = target; all.value = false; taskPage.value = 0
}, { immediate: true })
watch(() => props.plan.current_plan.id, () => { page.value = Math.min(page.value, pages.value - 1); taskPage.value = Math.min(taskPage.value, taskPages.value - 1) })
watch(selectedDay, () => { taskPage.value=0 })
// A task opened from search is located to its exact row, even past the first
// seven. It is shown in the flat "all tasks" list so a task that has no
// allocation today is still visible, then scrolled into view and focused.
watch(() => [props.locate, props.plan.goal.id], async () => {
  const target = props.locate
  if (!target) return
  const index = tasks.value.findIndex(task => task.id === target)
  if (index < 0) return
  all.value = true
  taskPage.value = Math.floor(index / 7)
  await nextTick()
  const row = document.querySelector<HTMLElement>(`[data-progress-task="${target}"]`)
  row?.scrollIntoView({ block: 'center' })
  row?.focus()
}, { immediate: true })
</script>

<template>
  <section class="goal-progress" aria-label="任务进度">
    <div class="progress-heading"><h3>任务进度</h3><span>{{ done }} / {{ tasks.length }} 已完成</span></div>
    <progress :value="done" :max="tasks.length || 1" :aria-label="`已完成 ${done} 项，共 ${tasks.length} 项任务`"></progress>
    <div class="progress-week"><span>{{ short(days[0]!.date) }} — {{ short(days[6]!.date) }}</span><div><button aria-label="进度上一周" :disabled="disabled || page===0" @click="move(-1)">‹</button><button aria-label="进度下一周" :disabled="disabled || page+1>=pages" @click="move(1)">›</button></div></div>
    <div class="progress-chart-scroll"><div class="progress-bars" aria-label="每天的完成任务数，蓝色为已完成，灰色为未完成">
      <button v-for="day in days" :key="day.date" class="progress-column" :class="{ selected: selectedDay===day.date }" :data-progress-date="day.date" :aria-pressed="selectedDay===day.date" :aria-label="`${day.date}，已完成 ${day.done} 项，共 ${day.total} 项`" :disabled="disabled" @click="selectedDay=day.date; all=false">
        <span class="progress-value">{{ day.total ? day.done+'/'+day.total : '—' }}</span>
        <span class="progress-plot"><span class="progress-total" :style="{ height: (day.total/maximum*100)+'%' }"><span class="progress-done" :style="{ height: (day.total ? day.done/day.total*100 : 0)+'%' }"></span></span></span>
        <span>{{ short(day.date) }}</span>
      </button>
    </div></div>
    <div class="progress-detail-heading"><h3>{{ all ? '全部任务' : selectedDay+' 的任务' }}</h3><button class="text-button" :disabled="disabled" @click="all=!all; taskPage=0">{{ all ? '按日期查看' : '按任务查看' }}</button></div>
    <p v-if="!visibleTasks.length" class="muted small">这一天没有安排任务。</p>
    <div v-for="task in visibleTasks" :key="task.id" :data-progress-task="task.id" :class="{ 'progress-task-located': locate === task.id }" tabindex="-1" class="progress-task-row"><div><strong>{{ task.title }}</strong><span class="muted small">{{ all && task.due_on ? task.due_on + ' · ' : '' }}预计 {{ task.estimated_minutes }} 分钟</span></div><TaskStatusControl :task-id="task.id" :title="task.title" :status="task.status" :goal-status="plan.goal.status" :disabled="disabled" @change="(id, status) => emit('change', id, status)" /></div>
    <div v-if="taskPages>1" class="progress-pagination"><button :disabled="disabled || taskPage===0" @click="taskPage--">上一页</button><span>{{ taskPage+1 }} / {{ taskPages }}</span><button :disabled="disabled || taskPage+1>=taskPages" @click="taskPage++">下一页</button></div>
    <p class="progress-legend"><i></i>已完成 <i class="pending"></i>未完成</p>
  </section>
</template>

<style scoped>
.goal-progress { margin:24px 0; }
.progress-heading,.progress-week,.progress-detail-heading,.progress-pagination { display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap; }
.progress-heading h3,.progress-detail-heading h3 { margin:0; }
.progress-heading span,.progress-week,.progress-value,.progress-legend { font-size:12px;color:var(--muted); }
progress { appearance:none;width:100%;height:8px;display:block;margin:12px 0 20px;border:0;border-radius:4px;background:var(--line); }
progress::-webkit-progress-bar { background:var(--line);border-radius:4px; } progress::-webkit-progress-value { background:var(--accent);border-radius:4px; } progress::-moz-progress-bar { background:var(--accent);border-radius:4px; }
.progress-week > div { display:flex;gap:8px; }.progress-week button { padding:6px 12px;min-width:44px; }
.progress-chart-scroll { overflow-x:auto; }.progress-bars { display:grid;grid-template-columns:repeat(7,minmax(44px,1fr));gap:6px;min-width:344px;margin:12px 0 8px; }
.progress-column { border:0;border-bottom:2px solid transparent;border-radius:0;padding:8px 4px;font-size:12px;min-width:0; }.progress-column.selected { border-bottom-color:var(--accent);background:var(--accent-soft); }
.progress-plot { display:flex;align-items:flex-end;justify-content:center;height:88px;margin:8px 0; }.progress-total { display:flex;align-items:flex-end;width:20px;background:var(--line);border-radius:3px 3px 0 0; }.progress-done { display:block;width:100%;background:var(--accent);border-radius:3px 3px 0 0; }
.progress-detail-heading { margin:20px 0 8px; }.progress-detail-heading h3 { font-size:13px; }.progress-task-row { padding:14px 0;border-top:1px solid var(--line); }.progress-task-row > div:first-child { display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:8px; }.progress-task-row strong { font-size:14px;overflow-wrap:anywhere; }
.progress-pagination { margin:16px 0;font-size:12px; }.progress-legend { display:flex;align-items:center;gap:8px;margin:16px 0 0; }.progress-legend i { width:10px;height:10px;background:var(--accent);border-radius:2px; }.progress-legend i.pending { background:var(--line);margin-left:12px; }
.progress-task-row:focus { outline:none; }.progress-task-located { background:var(--accent-soft);box-shadow:inset 3px 0 0 var(--accent);padding-inline:12px; }
@media(max-width:760px) { .progress-bars { min-width:320px;gap:2px; }.progress-chart-scroll { margin:0 -2px; } }
</style>
