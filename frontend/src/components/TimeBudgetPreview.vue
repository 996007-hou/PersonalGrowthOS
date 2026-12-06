<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { BudgetProposal } from '../budget-api'
import { budgetStateLabel } from '../budget-api'
import { datesBetween, plusDate } from '../calendar-plan'

const props = defineProps<{ today: string; selected: string; savedProfile: boolean; dirty: boolean;
  busy: boolean; blocked: boolean; proposal: BudgetProposal | null; stale: boolean }>()
const emit = defineEmits<{ prepare: [period: { from_date: string; until_date: string }]; confirm: []; reject: []; invalidate: [] }>()
const from = ref(props.selected < props.today ? props.today : props.selected)
const until = ref(plusDate(from.value, 6)), panel = ref<HTMLDetailsElement | null>(null)
const option = computed(() => props.proposal?.options[0])
const page = ref(0)
const visibleDays = computed(() => option.value?.impact.days.slice(page.value * 7, page.value * 7 + 7) ?? [])
const invalid = computed(() => from.value < props.today ? '从今天或未来日期开始，历史预算保留。' : !datesBetween(from.value, until.value, 366).length ? '请填写 1–366 天的有效日期范围。' : '')
const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
const amount = (minutes: number | null) => minutes === null ? '未设置' : minutes + ' 分钟'
const directionContract = '<!-- THESIS: 一次核对七天日期预算与任务影响。 OWN-WORLD: 沿用 A 工作台，白色表面、深蓝文字和蓝色确认操作。 STORY: 对比原预算与真实窗口计算，未知保留，任务完整。 FIRST VIEWPORT: 周视图保持主角，预算入口折叠；展开后日期范围在上，七天比较在下。 FORM: 普通分行比较与逐项依据，长期范围按七天分页，确认不自动挪动任务。 -->'
watch([from, until], () => emit('invalidate'))
watch(() => props.proposal?.id, async value => {
  if (!value) return
  page.value = 0
  if (panel.value) panel.value.open = true
  await nextTick()
  const heading = document.getElementById('budget-preview-title')
  heading?.scrollIntoView({ block: 'start' }); heading?.focus({ preventScroll: true })
})
function prepare() { if (!invalid.value) emit('prepare', { from_date: from.value, until_date: until.value }) }
</script>

<template>
  <div hidden v-html="directionContract"></div>
  <details ref="panel" class="budget-management">
    <summary>日期预算与任务影响 <span>{{ proposal ? '有待核对预览' : '按已保存设置计算' }}</span></summary>
    <p class="muted">核对真实空档和任务占用，确认采用所选范围内全部可计算日期；未知日期保留原预算。</p>
    <p v-if="!savedProfile" class="budget-guidance">先在“投入习惯与长期范围”保存你愿意投入的窗口。界面建议值还没有作为你的时间限制。</p>
    <p v-if="dirty" class="muted small">本次使用已保存设置；上方未保存的草案会保留。</p>
    <form class="budget-period" @submit.prevent="prepare">
      <label>预算开始日期<input v-model="from" type="date" :min="today" :disabled="busy || blocked" required></label>
      <label>预算结束日期<input v-model="until" type="date" :min="from" :disabled="busy || blocked" required></label>
      <button :class="{ primary: !proposal || stale }" type="submit" :disabled="busy || blocked || !!invalid || !savedProfile">{{ busy ? '正在检查…' : proposal ? '重新生成预算预览' : '预览日期预算' }}</button>
    </form>
    <p v-if="invalid" class="inline-error" role="alert">{{ invalid }}</p>
    <div v-if="proposal" class="budget-review">
      <h2 id="budget-preview-title" tabindex="-1">核对日期预算</h2>
      <p v-if="stale" class="budget-guidance" role="status">日期已修改，重新生成预览后才能确认。</p>
      <template v-else-if="option">
        <p>{{ option.changes.from_date }} 至 {{ option.changes.until_date }}：{{ option.impact.adoptable_days }} 天可采用计算结果，其中 {{ option.impact.changed_days }} 天分钟数变化。</p>
        <p v-if="option.impact.unknown_days" class="muted">{{ option.impact.unknown_days }} 天资料待补充，保留原预算。</p>
        <p v-if="option.impact.unresolved_days.length" class="budget-guidance">{{ option.impact.unresolved_days.length }} 天任务安排仍需核对。确认采用预算后，任务不会自动挪动或缩短。</p>
        <div class="budget-comparison" role="table" aria-label="日期预算前后比较">
          <div class="budget-columns" role="row"><span role="columnheader">日期</span><span role="columnheader">原预算</span><span role="columnheader">本次采用</span><span role="columnheader">任务占用 / 核对</span></div>
          <div v-for="day in visibleDays" :key="day.local_date" class="budget-day" role="row">
            <span role="cell">{{ day.local_date }}</span><span role="cell">{{ amount(day.previous_minutes) }}</span>
            <span role="cell">{{ day.available_minutes === null ? '保留原值' : amount(day.available_minutes) }}<small>{{ budgetStateLabel(day.state) }}</small></span>
            <span role="cell">{{ day.planned_minutes }} 分钟<small v-if="day.deficit_minutes">共享预算超出 {{ day.deficit_minutes }} 分钟</small><small v-if="day.clock_conflicts">{{ day.clock_conflicts }} 项已定时任务冲突</small><small v-if="!day.deficit_minutes && !day.clock_conflicts && day.available_minutes !== null">{{ day.tasks.length ? '日期总量可容纳，任务保持' : '无已保存任务' }}</small></span>
          </div>
        </div>
        <div v-if="option.impact.days.length > 7" class="budget-pagination"><button :disabled="busy || page === 0" aria-label="预算预览前七天" @click="page--">‹</button><span>{{ visibleDays[0]?.local_date }} 至 {{ visibleDays.at(-1)?.local_date }}</span><button :disabled="busy || (page+1)*7 >= option.impact.days.length" aria-label="预算预览后七天" @click="page++">›</button></div>
        <details class="budget-explanation"><summary>查看本页七天的空档、依据与逐项任务</summary>
          <section v-for="day in visibleDays" :key="day.local_date" class="budget-detail">
            <h3>{{ day.local_date }} · {{ budgetStateLabel(day.state) }}</h3>
            <p v-if="day.state === 'known'" class="muted small">可用时间块 {{ day.usable_minutes }} 分钟 · 零碎时间 {{ day.fragmented_minutes }} 分钟 · 本日上限 {{ day.limit_minutes }} 分钟{{ day.light_applied ? '（采用已保存的繁忙日上限）' : '' }}。课程 / 工作并集 {{ day.busy_minutes }} 分钟，前后缓冲 {{ day.buffer_minutes }} 分钟，最小块 {{ day.minimum_block }} 分钟。</p>
            <p v-if="day.gaps.length">空档：{{ day.gaps.map(gap => clock(gap.start) + '–' + clock(gap.end)).join('、') }}</p>
            <p v-if="day.unknown_sources.length" class="muted small">{{ day.unknown_sources.join('、') }} 未覆盖这一天。</p>
            <p v-for="task in day.tasks" :key="task.task_id" class="budget-task">{{ task.goal_title }} · {{ task.title }}：{{ task.before_date }}，{{ task.before_minutes }} → {{ task.after_minutes }} 分钟，保持日期{{ task.locked ? ' · 已锁定' : '' }}{{ task.clock_conflict ? ' · 钟点冲突待调整' : '' }}。</p>
          </section>
          <ul><li v-for="text in option.assumptions" :key="text">{{ text }}</li></ul>
        </details>
      </template>
      <div class="form-actions"><button :disabled="busy" @click="emit('reject')">放弃预算预览</button><button v-if="proposal.state === 'pending' && !stale" class="primary" :disabled="busy" @click="emit('confirm')">确认采用 {{ option?.impact.adoptable_days }} 天预算</button></div>
      <p class="muted small">确认采用可计算日期的预算，任务日期、完整工作量、期限和已保存版本保持原样。预览有效 30 分钟。</p>
    </div>
  </details>
</template>

<style scoped src="../time-budget-preview.css"></style>
