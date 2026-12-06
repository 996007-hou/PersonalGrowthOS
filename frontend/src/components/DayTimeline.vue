<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { CalendarDay, CalendarTask } from '../time-api'
import TaskStatusControl from './TaskStatusControl.vue'

const props = defineProps<{ day?: CalendarDay; selected: string; busy: boolean }>()
const emit = defineEmits<{ task: [id: string, status: 'done' | 'todo']; openTime: [] }>()
type Entry = { key: string; kind: 'task' | 'event'; title: string; start: number | null; end: number | null; task?: CalendarTask; event?: CalendarDay['events'][number] }
const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
const hasClock = (task: CalendarTask) => Number.isInteger(task.start_minute) && Number.isInteger(task.end_minute) && task.end_minute! > task.start_minute!
const entries = computed<Entry[]>(() => [
  ...(props.day?.events ?? []).map((event, index) => ({ key: `event:${event.source_id}:${event.rule_key}:${index}`, kind: 'event' as const, title: event.title, start: event.start, end: event.end, event })),
  ...(props.day?.tasks ?? []).map(task => ({ key: `task:${task.task_id}:${task.order}`, kind: 'task' as const, title: task.title, start: hasClock(task) ? task.start_minute! : null, end: hasClock(task) ? task.end_minute! : null, task })),
])
const timed = computed(() => entries.value.filter(entry => entry.start !== null).sort((a, b) => a.start! - b.start! || a.key.localeCompare(b.key)))
const pending = computed(() => entries.value.filter(entry => entry.start === null))
const selectedKey = ref('')
const selectedEntry = computed(() => entries.value.find(entry => entry.key === selectedKey.value) ?? timed.value.find(entry => entry.kind === 'task') ?? timed.value[0] ?? pending.value[0])
watch(() => props.selected, () => { selectedKey.value = '' })
function timing(entry: Entry) { return entry.event?.all_day ? '全天' : entry.start === null ? '时段待核对' : `${clock(entry.start)}–${clock(entry.end!)}` }
function overlapping(entry: Entry) { return !!entry.event && !entry.event.transparent && props.day?.events.some(other => other !== entry.event && !other.transparent && other.start < entry.end! && entry.start! < other.end) }
async function selectEntry(entry: Entry) {
  selectedKey.value = entry.key
  await nextTick()
  if (window.matchMedia('(max-width: 800px)').matches) focusDetail()
}
function focusDetail() {
  const heading = document.getElementById('timeline-detail-title')
  if (!heading) return
  heading.focus({ preventScroll: true })
  heading.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
}
</script>

<template>
  <section class="day-workspace" aria-label="所选日完整安排">
    <div class="day-timeline">
      <div class="timeline-heading"><h2>当天安排</h2><span>{{ timed.length }} 项已知时段</span></div>
      <div v-if="timed.length" class="timeline-entries">
        <article v-for="entry in timed" :key="entry.key" class="timeline-entry" :class="{ 'is-selected': selectedEntry?.key === entry.key, 'is-task': entry.kind === 'task', 'is-completed': entry.task?.status === 'done' }">
          <div class="timeline-clock"><span>{{ entry.event?.all_day ? '全天' : clock(entry.start!) }}</span><small v-if="!entry.event?.all_day">{{ clock(entry.end!) }}</small></div>
          <div class="timeline-entry-body">
            <button class="timeline-pick" :aria-pressed="selectedEntry?.key === entry.key" :aria-label="'查看安排：'+entry.title" @click="selectEntry(entry)">
              <span class="timeline-item-top"><strong>{{ entry.title }}</strong><span class="timeline-kind">{{ entry.kind==='task' ? '目标任务' : entry.event?.transparent ? '提醒' : '固定安排' }}</span></span>
              <span class="timeline-item-note">{{ entry.task ? entry.task.goal_title+' · '+entry.task.planned_minutes+' 分钟' : [entry.event?.teacher,entry.event?.location].filter(Boolean).join(' · ') || timing(entry) }}</span>
            </button>
            <p v-if="overlapping(entry)" class="timeline-warning">与另一项固定日程时间重叠</p>
            <p v-if="entry.event?.review_notes.length" class="timeline-review">{{ entry.event.review_notes.join('；') }}</p>
            <TaskStatusControl v-if="entry.task" :task-id="entry.task.task_id" :title="entry.task.title" :status="entry.task.status" :goal-status="entry.task.goal_status" :disabled="busy" @change="(id,status)=>emit('task',id,status)" />
          </div>
        </article>
      </div>
      <div v-else class="timeline-empty"><span class="timeline-empty-mark" aria-hidden="true">—</span><h3>这一天，还没有明确的时段</h3><p>导入课表或记录固定安排，再核对目标任务的时间。</p><button @click="emit('openTime')">添加固定安排</button></div>

      <section v-if="pending.length" class="timeline-pending" aria-labelledby="pending-timeline-title">
        <div class="timeline-heading"><h3 id="pending-timeline-title">时段待核对</h3><span>{{ pending.length }} 项 · 保留完整任务</span></div>
        <article v-for="entry in pending" :key="entry.key" class="pending-entry" :class="{ 'is-selected': selectedEntry?.key === entry.key, 'is-completed': entry.task?.status==='done' }">
          <button class="timeline-pick" :aria-pressed="selectedEntry?.key === entry.key" :aria-label="'查看安排：'+entry.title" @click="selectEntry(entry)"><strong>{{ entry.title }}</strong><span class="timeline-item-note">{{ entry.task?.goal_title }} · {{ entry.task?.planned_minutes }} 分钟</span></button>
          <TaskStatusControl v-if="entry.task" :task-id="entry.task.task_id" :title="entry.task.title" :status="entry.task.status" :goal-status="entry.task.goal_status" :disabled="busy" @change="(id,status)=>emit('task',id,status)" />
        </article>
      </section>
      <p v-if="day && !day.coverage_known" class="timeline-coverage">{{ day.unknown_sources.filter(Boolean).join('、') || '固定日程' }}覆盖待核对，未记录不代表没有安排。</p>
    </div>

    <aside class="timeline-detail" aria-label="所选安排详情">
      <template v-if="selectedEntry">
        <span class="detail-category"><span aria-hidden="true">{{ selectedEntry.kind==='task' ? '◉' : '◷' }}</span>{{ selectedEntry.kind==='task' ? '目标任务' : selectedEntry.event?.transparent ? '日程提醒' : '固定安排' }}</span>
        <h2 id="timeline-detail-title" tabindex="-1">{{ selectedEntry.title }}</h2>
        <dl class="timeline-facts">
          <div><dt>计划时段</dt><dd>{{ timing(selectedEntry) }}</dd></div>
          <template v-if="selectedEntry.task"><div><dt>计划投入</dt><dd>{{ selectedEntry.task.planned_minutes }} 分钟</dd></div><div><dt>所属目标</dt><dd>{{ selectedEntry.task.goal_title }}</dd></div><div><dt>任务状态</dt><dd>{{ selectedEntry.task.status==='done' ? '已完成' : selectedEntry.task.status==='in_progress' ? '进行中' : selectedEntry.task.status==='dropped' ? '已移除' : '待完成' }}</dd></div></template>
          <template v-else-if="selectedEntry.event"><div><dt>日程类型</dt><dd>{{ selectedEntry.event.kind==='course' ? '课程' : selectedEntry.event.kind==='work' ? '工作 / 班表' : '个人 / 休息' }}</dd></div><div v-if="selectedEntry.event.teacher"><dt>教师</dt><dd>{{ selectedEntry.event.teacher }}</dd></div><div v-if="selectedEntry.event.location"><dt>地点</dt><dd>{{ selectedEntry.event.location }}</dd></div><div><dt>时间占用</dt><dd>{{ selectedEntry.event.transparent ? '仅提醒，不占用时间' : '固定安排' }}</dd></div></template>
        </dl>
        <div class="timeline-detail-note"><h3>核对说明</h3><p>{{ selectedEntry.task ? selectedEntry.start===null ? '任务保留在这一天；具体时段仍需核对，不会自动填入空闲时间。' : '计划时段与实际用时分开记录。完成整项任务仍需你明确确认。' : '固定日程用于核对时间安排，不作为目标任务标记完成。' }}</p><p v-if="selectedEntry.event?.review_notes.length">{{ selectedEntry.event.review_notes.join('；') }}</p><p v-if="overlapping(selectedEntry)" class="timeline-warning">与另一项固定日程时间重叠，请核对。</p></div>
      </template>
      <template v-else><span class="detail-category">所选日的下一步</span><h2>从一件想做的事开始</h2><p class="detail-empty-note">从页头新建目标，核对时间和可执行的步骤。已有安排时，选择一项即可在这里查看详情。</p></template>
    </aside>
    <button v-if="selectedEntry" class="detail-jump text-button" @click="focusDetail">跳到安排详情</button>
  </section>
</template>
