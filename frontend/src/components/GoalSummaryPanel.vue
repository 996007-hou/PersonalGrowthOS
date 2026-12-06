<script setup lang="ts">
import { computed } from 'vue'
import type { SavedPlan } from '../api'

const props = defineProps<{ plans: SavedPlan[]; disabled: boolean }>()
/* B组20261022：U06要求日程页工具入口唯一，时间设置/调整安排入口只保留在页头（TimeSettings 的 masthead-tools），
   本组件不再重复输出工具入口，只保留目标摘要；openGoals 保留。 */
const emit = defineEmits<{ openGoals: [] }>()

/* 只使用已读取的计划：计数按唯一、非 dropped 任务，不把 allocations 当任务数。 */
const summaries = computed(() => props.plans
  .filter(plan => plan.goal.status === 'active')
  .map(plan => {
    const tasks = plan.tasks.filter(task => task.status !== 'dropped')
    const done = tasks.filter(task => task.status === 'done').length
    return { id: plan.goal.id, title: plan.goal.title, done, total: tasks.length,
      percent: tasks.length ? Math.round((done / tasks.length) * 100) : 0 }
  })
  .sort((a, b) => (a.percent - b.percent) || a.title.localeCompare(b.title, 'zh-CN')))
</script>

<template>
  <aside class="day-aside" aria-label="目标摘要">
    <section class="side-panel" aria-labelledby="goal-summary-title">
      <div class="side-panel-head">
        <h2 id="goal-summary-title">我的目标</h2>
        <button class="text-button" type="button" :disabled="disabled" @click="emit('openGoals')">全部<span aria-hidden="true"> ›</span></button>
      </div>
      <p v-if="!summaries.length" class="muted small">还没有进行中的目标。在日程页写下想完成的事即可开始。</p>
      <ul v-else class="goal-summary-list">
        <li v-for="item in summaries.slice(0, 4)" :key="item.id" class="goal-summary-item" :class="{ 'is-complete': item.total > 0 && item.done === item.total }">
          <div class="goal-summary-line"><strong>{{ item.title }}</strong><span>{{ item.done }} / {{ item.total }} 项任务</span></div>
          <div class="goal-summary-bar" role="img" :aria-label="`${item.title}：${item.total} 项任务中已完成 ${item.done} 项`"><i :style="{ width: item.percent + '%' }"></i></div>
        </li>
      </ul>
      <p v-if="summaries.length > 4" class="muted small">另有 {{ summaries.length - 4 }} 个进行中的目标，可在「我的目标」查看。</p>
      <p class="muted small">计数为整项目标任务，与当天待办分开表达。</p>
    </section>
  </aside>
</template>

<style scoped>
.day-aside { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
/* 摘要与工具入口的样式必须自持：calendar-overview.css 是 scoped 的，够不到本组件内部。 */
.goal-summary-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; }
.goal-summary-item { padding: 13px 0; border-bottom: 1px solid var(--line); }
.goal-summary-item:last-child { border-bottom: 0; padding-bottom: 4px; }
.goal-summary-line { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; }
.goal-summary-line strong { font-size: 13.5px; font-weight: 600; overflow-wrap: anywhere; }
.goal-summary-line span { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
.goal-summary-bar { height: 5px; margin-top: 9px; border-radius: 999px; background: var(--canvas-sunken); overflow: hidden; }
.goal-summary-bar i { display: block; height: 100%; border-radius: 999px; background: var(--accent); }
.goal-summary-item.is-complete .goal-summary-bar i { background: var(--positive); }
</style>
