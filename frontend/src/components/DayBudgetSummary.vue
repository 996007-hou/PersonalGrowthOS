<script setup lang="ts">
import type { SavedBudget } from '../budget-api'
const props = defineProps<{ budget: SavedBudget }>()
const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
</script>
<template>
  <section class="day-budget" aria-label="所选日共享预算">
    <p><strong>日期预算 {{ props.budget.available_minutes }} 分钟</strong><span>全部目标已安排 {{ props.budget.assessment.planned_minutes }} 分钟 · {{ props.budget.budget_mode === 'derived_windows' ? '由已保存窗口计算' : '已确认净预算' }}</span></p>
    <p v-if="props.budget.assessment.deficit_minutes" class="budget-warning" role="status">共享任务总量超出预算 {{ props.budget.assessment.deficit_minutes }} 分钟，安排待调整；每项任务仍保留完整时长。</p>
    <p v-if="props.budget.assessment.clock_conflicts" class="budget-warning">{{ props.budget.assessment.clock_conflicts }} 项已定时任务与当前窗口或固定日程冲突。</p>
    <p v-if="props.budget.freshness === 'settings_changed'" class="muted small">时间设置已变化；这份已确认预算继续保留，请重新预览计算。</p>
    <details v-if="props.budget.calculation"><summary>预算怎么算的</summary><p v-if="props.budget.calculation.state === 'rest'">这一天由你设为休息日，预算为 0。</p><template v-else><p>可用时间块 {{ props.budget.calculation.usable_minutes }} 分钟，上限 {{ props.budget.calculation.limit_minutes }} 分钟，取较小值。零碎时间 {{ props.budget.calculation.fragmented_minutes }} 分钟未计入。</p><p>已核对空档：{{ props.budget.calculation.gaps.map(gap => clock(gap.start) + '–' + clock(gap.end)).join('、') || '无可用时间块' }}。</p></template></details>
  </section>
</template>
<style scoped>
.day-budget { padding: 14px 0; border-bottom: 1px solid var(--line); margin: 14px 0 18px; }
.day-budget p { line-height: 1.6; margin: 7px 0; font-size: 13.5px; }
.day-budget strong { display: block; font-weight: 600; color: var(--ink-strong); }
.day-budget span { display: block; color: var(--muted); font-size: 12.5px; margin-top: 2px; }
.day-budget details { color: var(--muted); font-size: 12.5px; }
.day-budget summary { cursor: pointer; color: var(--accent); margin-top: 10px; min-height: 28px; }
.budget-warning { color: var(--warning); font-size: 12.5px; }
</style>
