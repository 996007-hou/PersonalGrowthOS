<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { SavedPlan } from '../api'
import type { AdjustmentAllocation, AdjustmentProposal, AdjustmentScope } from '../adjustment-api'
import { adjustmentIssueLabel } from '../adjustment-api'
import { datesBetween, plusDate } from '../calendar-plan'

const props = defineProps<{ plans: SavedPlan[]; today: string; selected: string; busy: boolean; blocked: boolean;
  dirty: boolean; proposal: AdjustmentProposal | null; stale: boolean }>()
const emit = defineEmits<{ prepare: [scope: AdjustmentScope]; confirm: []; reject: []; invalidate: [] }>()
const from = ref(props.selected < props.today ? props.today : props.selected), until = ref(plusDate(from.value, 13))
const goals = ref<string[]>([]), panel = ref<HTMLDetailsElement | null>(null), page = ref(0), dayPage = ref(0)
const available = computed(() => props.plans.filter(plan => plan.goal.status === 'active'))
const option = computed(() => props.proposal?.options[0])
const differences = computed(() => [...(option.value?.impact.tasks ?? [])].sort((a,b) => Number(b.changed)-Number(a.changed) || a.goal_title.localeCompare(b.goal_title, 'zh-CN') || a.before[0]!.local_date.localeCompare(b.before[0]!.local_date) || a.before[0]!.order-b.before[0]!.order))
const visibleTasks = computed(() => differences.value.slice(page.value * 7, page.value * 7 + 7))
const visibleDays = computed(() => option.value?.impact.days.slice(dayPage.value*7, dayPage.value*7+7) ?? [])
const invalid = computed(() => from.value < props.today ? '从今天或未来日期开始，历史安排保留。'
  : !datesBetween(from.value, until.value, 366).length ? '请填写 1–366 天的有效日期范围。'
  : !goals.value.length ? '勾选本次允许调整的目标。' : goals.value.length > 20 ? '每次最多调整 20 个目标。' : '')
const clock = (minute: number) => String(Math.floor(minute/60)).padStart(2,'0')+':'+String(minute%60).padStart(2,'0')
function describe(items: AdjustmentAllocation[]) {
  return items.map(item => item.local_date + ' · ' + item.planned_minutes + ' 分钟 · '
    + (item.start_minute != null ? clock(item.start_minute)+'–'+clock(item.end_minute!) : item.start_minute === null ? '时段待核对' : '按日安排')).join('；')
}
const directionContract = '<!-- THESIS: 先选择目标，再核对完整任务前后安排。 OWN-WORLD: 沿用 A 白色工作面与蓝色确认操作。 STORY: 工作量和期限保持，差异可核对，无完整方案时保留原计划。 FIRST VIEWPORT: 紧凑周视图保持主角，调整入口折叠。 FORM: 明确目标范围，七项分页，正常分行差异与诊断，最终一次确认。 -->'
watch([from, until, goals], () => emit('invalidate'), { deep: true })
watch(() => props.proposal?.id, async value => {
  if (!value) return
  page.value=0; dayPage.value=0
  if(panel.value) panel.value.open=true
  await nextTick()
  const heading=document.getElementById('adjustment-review-title')
  heading?.scrollIntoView({block:'start'}); heading?.focus({preventScroll:true})
})
function prepare() { if(!invalid.value) emit('prepare',{from_date:from.value,until_date:until.value,goal_ids:[...goals.value]}) }
</script>

<template>
  <div hidden v-html="directionContract"></div>
  <details ref="panel" class="budget-management adjustment-management">
    <summary>调整已保存任务 <span>{{ proposal ? '有待核对预览' : '先选择允许调整的目标' }}</span></summary>
    <p class="muted">在已确认预算内重新安排未开始的普通任务。其他目标、锁定任务、已完成任务和每日指定日期保持。</p>
    <p v-if="dirty" class="muted small">本次采用已保存设置，上方未保存的时间设置草案会保留。</p>
    <form @submit.prevent="prepare">
      <div class="budget-period"><label>调整开始日期<input v-model="from" type="date" :min="today" :disabled="busy || blocked" required></label><label>调整结束日期<input v-model="until" type="date" :min="from" :disabled="busy || blocked" required></label></div>
      <fieldset class="adjustment-goals" :disabled="busy || blocked"><legend>允许调整的目标</legend>
        <label v-for="plan in available" :key="plan.goal.id"><input v-model="goals" type="checkbox" :value="plan.goal.id"><span><strong>{{ plan.goal.title }}</strong><small>期限 {{ plan.goal.deadline }}</small></span></label>
        <p v-if="!available.length" class="muted">先建立并确认一份目标计划，再预览调整。</p>
      </fieldset>
      <p v-if="invalid" class="muted small">{{ invalid }}</p>
      <button :class="{primary: !proposal || stale}" :disabled="busy || blocked || !!invalid" type="submit">{{ busy ? '正在核对…' : proposal ? '重新生成调整预览' : '预览任务调整' }}</button>
    </form>
    <div v-if="proposal" class="budget-review adjustment-review">
      <h2 id="adjustment-review-title" tabindex="-1">核对任务调整</h2>
      <p v-if="stale" class="budget-guidance" role="status">范围或目标已修改，重新生成预览后才能确认。</p>
      <template v-else-if="option">
        <p>{{ option.changes.from_date }} 至 {{ option.changes.until_date }} · {{ option.changes.goal_ids.length }} 个目标 · 完整工作量 {{ option.impact.total_minutes }} 分钟。</p>
        <p v-if="option.impact.issues.length" class="budget-guidance">未找到完整方案，全部原安排保持。先核对下方缺口与保留条件。</p>
        <p v-else-if="!option.impact.changed_tasks" class="muted">本次没有需要保存的调整，当前安排保持。</p>
        <p v-else>{{ option.impact.changed_goals }} 个目标、{{ option.impact.changed_tasks }} 项任务将调整；{{ option.impact.preserved_tasks }} 项任务保持。调整后的普通任务按日保存，具体钟点重新核对。</p>
        <ul v-if="option.impact.issues.length" class="adjustment-issues"><li v-for="(issue,index) in option.impact.issues" :key="index">{{ [issue.local_date, issue.title].filter(Boolean).join(' · ') }} {{ adjustmentIssueLabel(issue) }}</li></ul>
        <div class="adjustment-differences">
          <section v-for="task in visibleTasks" :key="task.task_id"><h3>{{ task.title }} <span>{{ task.changed ? '调整' : '保持' }}</span></h3><p class="muted small">{{ task.goal_title }} · {{ task.minutes }} 分钟{{ task.reason ? ' · '+task.reason : '' }}</p><dl><div><dt>原安排</dt><dd>{{ describe(task.before) }}</dd></div><div><dt>本次安排</dt><dd>{{ describe(task.after) }}</dd></div></dl></section>
        </div>
        <div v-if="differences.length>7" class="budget-pagination"><button :disabled="busy || page===0" aria-label="前七项任务调整" @click="page--">‹</button><span>第 {{ page*7+1 }}–{{ Math.min((page+1)*7,differences.length) }} 项，共 {{ differences.length }} 项</span><button :disabled="busy || (page+1)*7>=differences.length" aria-label="后七项任务调整" @click="page++">›</button></div>
        <details class="budget-explanation"><summary>查看日期容量与调整依据</summary>
          <p v-for="day in visibleDays" :key="day.local_date">{{ day.local_date }}：已确认预算 {{ day.confirmed_minutes===null ? '未设置' : day.confirmed_minutes+' 分钟' }}，本次可安排 {{ day.usable_minutes===null ? '待核对' : day.usable_minutes+' 分钟' }}，任务 {{ day.planned_minutes }} 分钟{{ day.deficit_minutes ? '，仍超出 '+day.deficit_minutes+' 分钟' : '' }}。</p>
          <div v-if="option.impact.days.length>7" class="budget-pagination"><button :disabled="busy || dayPage===0" aria-label="调整依据前七天" @click="dayPage--">‹</button><span>{{ visibleDays[0]?.local_date }} 至 {{ visibleDays.at(-1)?.local_date }}</span><button :disabled="busy || (dayPage+1)*7>=option.impact.days.length" aria-label="调整依据后七天" @click="dayPage++">›</button></div>
          <ul><li v-for="text in option.assumptions" :key="text">{{ text }}</li></ul>
        </details>
      </template>
      <div class="form-actions"><button :disabled="busy" @click="emit('reject')">放弃调整预览</button><button v-if="proposal.state==='pending' && !stale" class="primary" :disabled="busy" @click="emit('confirm')">确认调整 {{ option?.impact.changed_goals }} 个目标</button></div>
      <p class="muted small">确认覆盖完整目标范围，保留旧计划版本；不增加投入时间或更改期限。预览有效 30 分钟。</p>
    </div>
  </details>
</template>

<style scoped src="../time-budget-preview.css"></style>
<style scoped>
.adjustment-goals { margin: 16px 0; padding: 0; border: 0; }
.adjustment-goals legend { margin-bottom: 8px; font-weight: 650; }
.adjustment-goals label { display: flex; flex-direction: row; gap: 12px; align-items: flex-start; padding: 8px 0; margin: 0; }
.adjustment-goals input { width: auto; margin-top: 4px; }
.adjustment-goals small { display: block; color: var(--muted); }
.adjustment-goals span { min-width: 0; overflow-wrap: anywhere; }
.adjustment-management .budget-period { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); max-width: 600px; }
.adjustment-differences section { padding: 16px 0; border-bottom: 1px solid var(--line); }
.adjustment-differences h3 { margin: 0; overflow-wrap: anywhere; }
.adjustment-differences h3 span { font-size: 12px; font-weight: 500; color: var(--muted); margin-left: 8px; }
.adjustment-differences p { margin: 8px 0; }
.adjustment-differences dl { margin: 0; }
.adjustment-differences dl div { display: grid; grid-template-columns: 80px 1fr; gap: 12px; margin-top: 8px; }
.adjustment-differences dt { color: var(--muted); }.adjustment-differences dd { margin: 0; overflow-wrap: anywhere; }
.adjustment-issues { padding-left: 24px; }.adjustment-issues li { margin: 8px 0; }
@media(max-width:760px) { .adjustment-differences dl div { grid-template-columns: 1fr; gap: 4px; }.adjustment-management .budget-period { grid-template-columns: 1fr; } }
</style>
