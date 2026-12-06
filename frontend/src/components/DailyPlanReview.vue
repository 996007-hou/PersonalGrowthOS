<script setup lang="ts">
import { computed } from 'vue'
import type { DailyProposal } from '../daily-api'
const props = defineProps<{ proposal: DailyProposal; busy: boolean }>()
const emit = defineEmits<{ confirm: []; reject: [] }>()
const option = computed(() => props.proposal.options[0]!)
const changedBudgets = computed(() => option.value.impact.days.filter(day => day.previous_budget !== day.proposed_budget))
const unknownDays = computed(() => option.value.impact.days.filter(day => day.timing_state === 'coverage_unknown'))
const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
</script>

<template>
  <section class="daily-plan-review" aria-labelledby="daily-save-title">
    <div class="review-heading"><div><p>保存前核对</p><h2 id="daily-save-title" tabindex="-1">确认每日安排</h2></div><span>{{ option.changes.goal.title }}</span></div>
    <p class="review-change">{{ option.impact.previous_days }} 天、{{ option.impact.previous_minutes }} 分钟 → {{ option.impact.practice_days }} 天、每天 {{ option.impact.practice_minutes }} 分钟</p>
    <p>截止 {{ option.changes.goal.deadline }} · 共 {{ option.impact.required_minutes }} 分钟。确认后每一天都能单独完成，旧计划保留为历史版本。</p>
    <div v-if="changedBudgets.length" class="budget-adjustments"><h3>一起调整日期投入预算</h3><p>按每日练习与其他目标用时安排，旧预算可以调整。</p><ul><li v-for="day in changedBudgets" :key="day.local_date"><span>{{ day.local_date }}</span><strong>{{ day.previous_budget === null ? '新增' : day.previous_budget + ' →' }} {{ day.proposed_budget }} 分钟</strong><small v-if="day.reserved_minutes">含其他目标 {{ day.reserved_minutes }} 分钟</small></li></ul></div>
    <p v-if="unknownDays.length" class="review-unknown">{{ unknownDays.length }} 天的课表未覆盖：先保存每天 {{ option.impact.practice_minutes }} 分钟的任务，具体时段待核对。</p>
    <details class="review-dates"><summary>核对全部 {{ option.impact.practice_days }} 天的时间与预算</summary><div class="review-date-table"><div v-for="day in option.impact.days" :key="day.local_date" class="review-date-row"><span>{{ day.local_date }}</span><strong>{{ day.start_minute === null ? '时段待核对' : clock(day.start_minute) + '–' + clock(day.end_minute!) }}</strong><span>预算 {{ day.proposed_budget }} 分钟</span></div></div></details>
    <details class="review-assumptions"><summary>安排依据</summary><ul><li v-for="assumption in option.assumptions" :key="assumption">{{ assumption }}</li></ul></details>
    <div class="review-actions"><button class="primary" :disabled="busy || proposal.state !== 'pending'" @click="emit('confirm')">确认并保存每日安排</button><button :disabled="busy" @click="emit('reject')">放弃保存预览</button></div>
  </section>
</template>

<style scoped>
.daily-plan-review { background: #fff; border: 1px solid #cad7e9; padding: 24px; margin: 22px 0; }
.review-heading { display: flex; justify-content: space-between; gap: 16px; align-items: center; }
.review-heading p { color: #637087; font-size: 12px; margin: 0 0 5px; }
.review-heading h2 { font-size: 20px; margin: 0; }
.review-heading>span { color: #345684; overflow-wrap: anywhere; }
.review-change { font-size: 16px; font-weight: 650; margin: 18px 0 7px; }
.daily-plan-review>p { line-height: 1.6; }
.budget-adjustments { margin-top: 20px; }
.budget-adjustments h3 { font-size: 15px; margin: 0 0 5px; }
.budget-adjustments p { color: #637087; font-size: 13px; margin: 0 0 10px; }
.budget-adjustments ul { padding: 0; list-style: none; margin: 0; }
.budget-adjustments li { display: flex; gap: 20px; flex-wrap: wrap; padding: 9px 0; border-top: 1px solid #e5eaf2; font-size: 13px; }
.budget-adjustments small { color: #637087; }
.review-unknown { background: #f4f6fa; padding: 12px 14px; color: #536277; font-size: 13px; }
.review-dates, .review-assumptions { margin-top: 14px; font-size: 13px; }
summary { cursor: pointer; padding: 5px 0; }
.review-date-table { margin-top: 10px; }
.review-date-row { display: grid; grid-template-columns: 1fr 1.2fr 1fr; gap: 12px; padding: 10px 0; border-top: 1px solid #e5eaf2; }
.review-date-row strong { color: #345684; font-weight: 550; }
.review-assumptions li { line-height: 1.7; margin-top: 5px; }
.review-actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 22px; }
@media (max-width: 760px) { .daily-plan-review { padding: 18px 14px; } .review-heading { align-items: start; flex-direction: column; gap: 7px; } .review-date-row { gap: 6px; font-size: 11px; } .review-actions button { flex: 1 1 100%; } }
</style>
