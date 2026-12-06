<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { CalendarDay, CalendarTask } from '../time-api'
import TaskStatusControl from './TaskStatusControl.vue'

const props = defineProps<{ calendar: CalendarDay[]; selected: string; busy: boolean }>()
const emit = defineEmits<{ select: [date: string]; task: [id: string, status: 'done' | 'todo'] }>()
type Entry = { key: string; date: string; title: string; start: number; end: number; lane: number; lanes: number; task?: CalendarTask; event?: CalendarDay['events'][number] }
const clock = (n: number) => `${String(Math.floor(n / 60)).padStart(2,'0')}:${String(n % 60).padStart(2,'0')}`
// Minimum clickable height also participates in the lane collision calculation.
const visualEnd = (e: Entry) => Math.max(e.end,e.start+14/44*60)
const hasClock = (t: CalendarTask) => Number.isInteger(t.start_minute) && Number.isInteger(t.end_minute) && t.start_minute! >= 0 && t.end_minute! <= 1440 && t.end_minute! > t.start_minute!
const entries = computed<Entry[]>(() => props.calendar.flatMap(day => [
  ...day.events.filter(e => !e.all_day).map((e,i) => ({ key: `${day.local_date}:event:${e.source_id}:${e.rule_key}:${i}`, date: day.local_date, title:e.title, start:e.start, end:e.end, lane:0, lanes:1, event:e })),
  ...day.tasks.filter(hasClock).map(t => ({ key:`${day.local_date}:task:${t.task_id}:${t.order}`, date:day.local_date, title:t.title, start:t.start_minute!, end:t.end_minute!, lane:0, lanes:1, task:t })),
]))
const columns = computed(() => props.calendar.map(day => {
  const rows = entries.value.filter(e => e.date === day.local_date).sort((a,b) => a.start-b.start || a.end-b.end || a.key.localeCompare(b.key))
  let cluster: Entry[] = [], ends: number[] = [], clusterEnd = -1
  const finish = () => { for (const e of cluster) e.lanes=ends.length; cluster=[];ends=[] }
  for (const e of rows) {
    if (e.start >= clusterEnd) finish()
    let lane=ends.findIndex(end => end<=e.start)
    if (lane<0) lane=ends.length
    ends[lane]=visualEnd(e);e.lane=lane;cluster.push(e);clusterEnd=Math.max(clusterEnd,visualEnd(e))
  }
  finish();return { date:day.local_date, rows }
}))
const startHour = computed(() => Math.min(8,...entries.value.map(e => Math.floor(e.start/60))))
const endHour = computed(() => Math.max(20,...entries.value.map(e => Math.ceil(e.end/60))))
const hours = computed(() => Array.from({length:endHour.value-startHour.value+1},(_,i)=>startHour.value+i))
const gridHeight = computed(() => (endHour.value-startHour.value)*44)
const currentDay = computed(() => props.calendar.find(d => d.local_date===props.selected))
const pending = computed(() => currentDay.value?.tasks.filter(t=>!hasClock(t)) ?? [])
const allDay = computed<Entry[]>(() => props.calendar.flatMap(d=>d.events.filter(e=>e.all_day).map((e,i)=>({key:`${d.local_date}:all:${i}`,date:d.local_date,title:e.title,event:e,start:0,end:1440,lane:0,lanes:1}))))
const selectedKey = ref('')
const selectedEntry = computed(() => [...entries.value,...allDay.value].find(e=>e.key===selectedKey.value))
const hasActualOverlap = computed(() => selectedEntry.value && !selectedEntry.value.event?.all_day && entries.value.some(e=>e.key!==selectedEntry.value!.key && e.date===selectedEntry.value!.date && e.start<selectedEntry.value!.end && selectedEntry.value!.start<e.end))
const triggers = new Map<string,HTMLButtonElement>()
function rememberButton(key:string,element:unknown) { if (element instanceof HTMLButtonElement) triggers.set(key,element); else triggers.delete(key) }
async function closeDetail() { const key=selectedKey.value;selectedKey.value='';await nextTick();triggers.get(key)?.focus({preventScroll:true}) }
const detailTitle = ref<HTMLElement|null>(null)
watch(() => props.selected, () => { if (selectedEntry.value?.date !== props.selected) selectedKey.value='' })
async function pick(e: Entry) {
  emit('select',e.date);selectedKey.value=e.key;await nextTick()
  detailTitle.value?.focus({preventScroll:true})
  if (matchMedia('(max-width:800px)').matches) detailTitle.value?.scrollIntoView({block:'nearest',behavior:'instant'})
}
function position(e:Entry) {
  return {top:`${(e.start-startHour.value*60)/60*44}px`,height:`${Math.max(14,(e.end-e.start)/60*44)}px`,left:`calc(${e.lane/e.lanes*100}% + 3px)`,width:`calc(${100/e.lanes}% - 6px)`}
}
</script>

<template>
  <div class="week-canvas" aria-label="每周时间网格">
    <div v-if="allDay.length" class="week-all-day"><span>全天</span><button v-for="item in allDay" :key="item.key" :ref="el=>rememberButton(item.key,el)" class="week-all-day-entry" :disabled="busy" :aria-label="'查看全天安排：'+item.title" :aria-pressed="selectedKey===item.key" @click="pick(item)"><strong>{{ item.date.slice(5) }}</strong> {{ item.title }} <span class="muted">{{ item.event?.transparent ? '日程提醒' : '固定安排' }}</span></button></div>
    <div class="week-time-grid" :style="{height:gridHeight+'px'}">
      <div class="week-hour-gutter" aria-hidden="true"><span v-for="hour in hours" :key="hour" :style="{top:(hour-startHour)*44+'px'}">{{ clock(hour*60) }}</span></div>
      <div v-for="column in columns" :key="column.date" class="week-day-track" :class="{'is-selected-day':column.date===selected}" :aria-label="column.date+' 的已知时段'">
        <div v-for="hour in hours.slice(0,-1)" :key="hour" class="week-hour-line" :style="{top:(hour-startHour)*44+'px'}" aria-hidden="true"></div>
        <button v-for="e in column.rows" :key="e.key" :ref="el=>rememberButton(e.key,el)" class="week-event" :class="{'is-task':!!e.task,'is-done':e.task?.status==='done','is-picked':selectedKey===e.key,'is-short':e.end-e.start<35,'is-compact':e.end-e.start<90}" :style="position(e)" :aria-label="'查看安排：'+e.title+'，'+e.date+' '+clock(e.start)+'–'+clock(e.end)" :aria-pressed="selectedKey===e.key" :title="e.title+' '+clock(e.start)+'–'+clock(e.end)" :disabled="busy" @click="pick(e)"><strong>{{ e.task?.status==='done' ? '✓ ' : '' }}{{ e.title }}</strong><span>{{ clock(e.start) }}–{{ clock(e.end) }}</span><small>{{ e.task ? '目标任务' : e.event?.transparent ? '日程提醒' : '固定安排' }}</small></button>
      </div>
    </div>
  </div>
  <p v-if="!entries.length && !allDay.length" class="week-empty-note">这一周还没有已知时段。任务不会自动填入空白时间，可在“时间与课表”中添加固定安排。</p>
  <section v-if="selectedEntry" class="week-entry-detail" aria-label="所选安排详情">
    <div><span class="muted small">{{ selectedEntry.date }} · {{ selectedEntry.event?.all_day ? '全天' : clock(selectedEntry.start)+'–'+clock(selectedEntry.end) }}</span><h2 ref="detailTitle" tabindex="-1">{{ selectedEntry.title }}</h2><p class="muted">{{ selectedEntry.task ? selectedEntry.task.goal_title+' · 计划 '+selectedEntry.task.planned_minutes+' 分钟；实际用时单独记录。' : [selectedEntry.event?.teacher,selectedEntry.event?.location].filter(Boolean).join(' · ') || (selectedEntry.event?.transparent ? '日程提醒，不占用时间，不作为目标任务完成。' : '固定安排，不作为目标任务完成。') }}</p><p v-if="selectedEntry.event?.review_notes.length" class="muted small">{{ selectedEntry.event.review_notes.join('；') }}</p><p v-if="hasActualOverlap" class="week-overlap-note">与同日另一项安排时间重叠，请核对。</p></div>
    <TaskStatusControl v-if="selectedEntry.task" :task-id="selectedEntry.task.task_id" :title="selectedEntry.task.title" :status="selectedEntry.task.status" :goal-status="selectedEntry.task.goal_status" :disabled="busy" @change="(id,status)=>emit('task',id,status)" />
    <button class="text-button" @click="closeDetail">收起详情</button>
  </section>
  <section v-if="pending.length" class="week-pending" aria-label="所选日时段待核对任务"><div class="week-pending-heading"><h2>时段待核对</h2><span>{{ selected }} · {{ pending.length }} 项</span></div><article v-for="task in pending" :key="task.task_id" class="pending-entry" :class="{'is-completed':task.status==='done'}"><div class="pending-task-copy"><strong>{{ task.title }}</strong><span class="muted">{{ task.goal_title }} · {{ task.planned_minutes }} 分钟</span></div><span class="week-pending-label">时段待核对</span><TaskStatusControl :task-id="task.task_id" :title="task.title" :status="task.status" :goal-status="task.goal_status" :disabled="busy" @change="(id,status)=>emit('task',id,status)" /></article></section>
  <p v-if="currentDay && !currentDay.coverage_known" class="week-coverage-note">{{ currentDay.unknown_sources.filter(Boolean).join('、') || '固定日程' }}覆盖待核对，未记录不代表没有安排。</p>
</template>
