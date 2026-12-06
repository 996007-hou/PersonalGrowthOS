<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { SavedPlan } from '../api'
import type { RecordDetail } from '../record-api'
import type { AdjustmentAllocation, AdjustmentIssue } from '../adjustment-api'
import { datesBetween, plusDate } from '../calendar-plan'
import type { RecoveryDiagnosis, RecoveryDiagnosisScope, RecoveryProposal, RecoveryScope } from '../recovery-api'
import { RECOVERY_PAGE_SIZE, durationLabel, factStatusLabel, recoveryIssueLabel, statusLabel, strategyLabel } from '../recovery-api'

// 纯组件：只呈现与收集选择，所有请求、摘要、草案、失败及来源读取都由父组件负责。
const props = defineProps<{
  plans: SavedPlan[]; today: string; selected: string; busy: boolean; blocked: boolean; dirty: boolean
  diagnosis: RecoveryDiagnosis | null; diagnosisStale: boolean
  proposal: RecoveryProposal | null; stale: boolean
  source: RecordDetail | null; sourceError: string; sourceReviewIds: string[]
  aiAdvice?: Record<string, unknown> | null
}>()
const emit = defineEmits<{
  askAi: [scope: Record<string, unknown>]
  diagnose: [scope: RecoveryDiagnosisScope]
  prepare: [scope: RecoveryScope]
  confirm: [optionId: string]
  reject: []
  invalidate: [kind: 'diagnosis' | 'proposal']
  'open-source': [recordId: string]
  'close-source': []
}>()

const directionContract = '<!-- THESIS: 先只读诊断中断，再逐项选择过去任务，最后核对有限恢复方案。 OWN-WORLD: 沿用 A 白色工作面与蓝色确认操作。 STORY: 选择范围读诊断，勾选过去任务，预览两个完整工作量方案；无完整方案保持原计划。 FIRST VIEWPORT: 紧凑周视图保持主角，恢复入口按需折叠。 FORM: 明确目标 / 观察 / 重排范围，过去任务须明确勾选，七项分页，最终一次确认。 -->'

const start = props.selected && props.selected > props.today ? props.selected : props.today
const observeFrom = ref(plusDate(props.today, -6)), observeUntil = ref(props.today)
const futureFrom = ref(start), futureUntil = ref(plusDate(start, 13))
const goals = ref<string[]>([]), selectedPast = ref<string[]>([])
const panel = ref<HTMLDetailsElement | null>(null)
const factsPage = ref(0), pastPage = ref(0), missingPage = ref(0), diffPage = ref(0), dayPage = ref(0)

const available = computed(() => props.plans.filter(plan => plan.goal.status === 'active'))
// 任何选项都可选择查看明细；默认先显示可采用项，否则第一项。选择只为查看，
// 确认仍严格要求 complete、有变化、pending、未陈旧、未过期并已手动复核。
const defaultOption = (proposal: RecoveryProposal | null) =>
  proposal?.options.find(item => item.impact.complete && item.impact.changed_tasks > 0) ?? proposal?.options[0] ?? null
const chosen = ref<string | null>(defaultOption(props.proposal)?.option_id ?? null), reviewed = ref(false)
// 过期按本机时间随时间更新，不只在初次计算时判断。
const now = ref(Date.now())
const expired = computed(() => !!props.proposal?.expires_at && Date.parse(props.proposal.expires_at) <= now.value)
let clockTimer: ReturnType<typeof setInterval> | undefined
onMounted(() => { clockTimer = setInterval(() => { now.value = Date.now() }, 30000) })
onBeforeUnmount(() => { if (clockTimer) clearInterval(clockTimer) })
const scope = computed<RecoveryDiagnosisScope>(() => ({
  goal_ids: [...goals.value], diagnose_from: observeFrom.value, diagnose_until: observeUntil.value,
  from_date: futureFrom.value, until_date: futureUntil.value,
}))
const invalid = computed(() =>
  !goals.value.length ? '勾选允许恢复的目标。'
  : goals.value.length > 20 ? '每次最多恢复 20 个目标。'
  : observeFrom.value > observeUntil.value ? '观察起始不能晚于观察结束。'
  : !datesBetween(observeFrom.value, observeUntil.value).length ? '观察范围需为 1–366 天。'
  : observeUntil.value > props.today ? '观察结束不能晚于今天。'
  : futureFrom.value < props.today ? '重排范围从今天或未来开始。'
  : futureUntil.value < futureFrom.value ? '重排结束不能早于开始。'
  : !datesBetween(futureFrom.value, futureUntil.value).length ? '重排范围需为 1–366 天。'
  : observeUntil.value > futureFrom.value ? '观察结束不能晚于重排开始。' : '')

const options = computed(() => props.proposal?.options ?? [])
const chosenOption = computed(() => options.value.find(item => item.option_id === chosen.value) ?? null)
const eligiblePast = computed(() => props.diagnosis?.past_tasks.filter(task => task.eligible) ?? [])
// 在线恢复建议只作参考：不能替代本地诊断与可行性判断，也不产生任务状态或期限。
const adviceLines = computed(() =>
  Array.isArray(props.aiAdvice?.explanations) ? (props.aiAdvice!.explanations as string[]) : [],
)
const adviceCaveats = computed(() =>
  Array.isArray(props.aiAdvice?.caveats) ? (props.aiAdvice!.caveats as string[]) : [],
)
// 旧建议不能出现在另一份诊断或另一组过去任务上：目标 / 日期与勾选集合都必须一致。
const isTaskIdList = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every(item => typeof item === 'string' && item.length > 0)
// 顺序不是集合差异；重复 ID 说明这份范围本身可疑，同样拒绝。
const sameTaskIdSet = (left: string[], right: string[]) => {
  if (new Set(left).size !== left.length || new Set(right).size !== right.length) return false
  if (left.length !== right.length) return false
  const set = new Set(left)
  return right.every(item => set.has(item))
}
const adviceMatches = computed(() => {
  // 诊断已过期，屏幕上的数字不再对应旧建议。
  if (props.diagnosisStale) return false
  const scope = props.aiAdvice?.recovery_scope
  const current = props.diagnosis?.scope
  if (!scope || !current) return false
  const keys = ['goal_ids', 'diagnose_from', 'diagnose_until', 'from_date', 'until_date'] as const
  if (!keys.every(
    key =>
      JSON.stringify((scope as Record<string, unknown>)[key])
      === JSON.stringify((current as unknown as Record<string, unknown>)[key]),
  )) return false
  // 勾选的过去任务是材料身份的一部分：缺字段、非数组、异常成员或与当前勾选集合
  // 不同，都不能沿用旧建议。
  const captured = (scope as Record<string, unknown>).recover_task_ids
  if (!isTaskIdList(captured)) return false
  return sameTaskIdSet(captured, selectedPast.value)
})
const adviceStrategy = computed(() =>
  props.aiAdvice?.preferred_strategy === 'spread' ? '分散安排' : '尽早安排',
)
const canPrepare = computed(() => !!props.diagnosis && !props.diagnosisStale && !invalid.value && !props.busy && !props.blocked)
const adoptable = (optionId: string) => {
  const item = options.value.find(option => option.option_id === optionId)
  return !!item && item.impact.complete && item.impact.changed_tasks > 0
}
// 来源读取失败单独阻止确认：预览材料保持不变，不判定来源已替代或目标 / 范围改变。
// 记住用户点击的来源；未读回的来源由父级保持，关闭详情或重读别条来源不能解除。
const sourceTarget = ref<string | null>(null)
function requestSource(recordId: string) { sourceTarget.value = recordId; emit('open-source', recordId) }
const sourceBlocked = computed(() => props.sourceReviewIds.length > 0)
const canConfirm = computed(() => {
  const item = chosenOption.value
  return !!item && props.proposal?.state === 'pending' && !props.stale && !expired.value && !sourceBlocked.value && reviewed.value && !props.busy
    && item.impact.complete && item.impact.changed_tasks > 0
})

const slice = <T,>(items: T[], page: number) => items.slice(page * RECOVERY_PAGE_SIZE, page * RECOVERY_PAGE_SIZE + RECOVERY_PAGE_SIZE)
const factsTotal = computed(() => props.diagnosis?.facts.length ?? 0)
const pastTotal = computed(() => props.diagnosis?.past_tasks.length ?? 0)
const missingTotal = computed(() => props.diagnosis?.missing_dates.length ?? 0)
const differences = computed(() => [...(chosenOption.value?.impact.tasks ?? [])].sort((a, b) =>
  Number(b.changed) - Number(a.changed) || a.goal_title.localeCompare(b.goal_title, 'zh-CN') || a.title.localeCompare(b.title, 'zh-CN')))
const diffTotal = computed(() => differences.value.length)
const dayTotal = computed(() => chosenOption.value?.impact.days.length ?? 0)
const facts = computed(() => slice(props.diagnosis?.facts ?? [], factsPage.value))
const pastTasks = computed(() => slice(props.diagnosis?.past_tasks ?? [], pastPage.value))
const missingDates = computed(() => slice(props.diagnosis?.missing_dates ?? [], missingPage.value))
const visibleDiffs = computed(() => slice(differences.value, diffPage.value))
const visibleDays = computed(() => slice(chosenOption.value?.impact.days ?? [], dayPage.value))

// 每个选项各自一份 issue 页码；范围 / 预览变化时重置。
const issuePages = ref<Record<string, number>>({})
const issuePageOf = (optionId: string) => issuePages.value[optionId] ?? 0
const visibleIssues = (optionId: string, issues: AdjustmentIssue[]) => slice(issues, issuePageOf(optionId))
const setIssuePage = (optionId: string, page: number) => { issuePages.value = { ...issuePages.value, [optionId]: page } }

const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
function describe(items: AdjustmentAllocation[]) {
  return items.map(item => item.local_date + ' · ' + item.planned_minutes + ' 分钟 · '
    + (item.start_minute != null ? clock(item.start_minute) + '–' + clock(item.end_minute!) : item.start_minute === null ? '时段待核对' : '按日安排')).join('；')
}
// 单任务安排可能有很多段：超过三段时折叠，展开后可在限高内滚动，避免铺满默认页面。
const longAlloc = (task: { before: AdjustmentAllocation[]; after: AdjustmentAllocation[] }) =>
  task.before.length > 3 || task.after.length > 3
const optionTitle = (option: { title: string; changes: { strategy: string } }) => option.title || strategyLabel(option.changes.strategy)
const optionState = (optionId: string) => {
  const item = options.value.find(option => option.option_id === optionId)
  if (!item) return ''
  return !item.impact.complete ? '未找到完整方案' : item.impact.changed_tasks ? '可采用' : '无需调整'
}

function diagnose() { if (!invalid.value && !props.busy && !props.blocked) emit('diagnose', scope.value) }
function prepare() { if (canPrepare.value) emit('prepare', { ...scope.value, recover_task_ids: [...selectedPast.value] }) }

// 日期 / 目标变化使已读诊断失效；过去任务勾选变化只使预览失效。
watch([observeFrom, observeUntil, futureFrom, futureUntil, goals], () => emit('invalidate', 'diagnosis'), { deep: true })
watch(selectedPast, () => emit('invalidate', 'proposal'), { deep: true })
// 新的诊断清掉旧选择与分页，不能默认继承来源改变后的授权。
watch(() => props.diagnosis?.diagnosis_digest, () => {
  factsPage.value = 0; pastPage.value = 0; missingPage.value = 0; issuePages.value = {}; selectedPast.value = []
})
watch(() => props.proposal?.id, async value => {
  if (!value) return
  chosen.value = defaultOption(props.proposal)?.option_id ?? null; reviewed.value = false
  diffPage.value = 0; dayPage.value = 0; issuePages.value = {}
  if (panel.value) panel.value.open = true
  await nextTick()
  const heading = document.getElementById('recovery-review-title')
  heading?.scrollIntoView({ block: 'start' }); heading?.focus({ preventScroll: true })
})
// 选项或材料改变时清空复核勾选与明细分页。
watch([chosen, () => props.proposal?.id, () => props.stale], () => { reviewed.value = false; diffPage.value = 0; dayPage.value = 0 })
// 来源读取结果和未读回材料变化时重新核对；隐藏错误不解除确认门槛。
watch([() => props.sourceError, () => props.sourceReviewIds], () => { reviewed.value = false }, { deep: true })
</script>

<template>
  <div hidden v-html="directionContract"></div>
  <details ref="panel" class="budget-management recovery-management">
    <summary>恢复安排 <span>{{ proposal ? '有待核对方案' : diagnosis ? '已读取诊断' : '先选择范围读诊断' }}</span></summary>
    <p class="muted">读只读诊断，再勾选需要恢复的过去任务；在已确认预算内为普通未开始任务补可核对钟点。其他目标、锁定任务、已完成任务和每日指定日期保持。</p>
    <p v-if="dirty" class="muted small">本批采用已保存的时间设置，上方未保存草案会保留。</p>

    <form @submit.prevent="diagnose">
      <div class="budget-period">
        <label>观察起始<input v-model="observeFrom" type="date" :max="today" :disabled="busy || blocked" required></label>
        <label>观察结束<input v-model="observeUntil" type="date" :max="today" :disabled="busy || blocked" required></label>
      </div>
      <div class="budget-period">
        <label>重排起始<input v-model="futureFrom" type="date" :min="today" :disabled="busy || blocked" required></label>
        <label>重排结束<input v-model="futureUntil" type="date" :min="futureFrom" :disabled="busy || blocked" required></label>
      </div>
      <fieldset class="recovery-goals" :disabled="busy || blocked"><legend>允许恢复的目标</legend>
        <label v-for="plan in available" :key="plan.goal.id"><input v-model="goals" type="checkbox" :value="plan.goal.id"><span><strong>{{ plan.goal.title }}</strong><small>期限 {{ plan.goal.deadline }}</small></span></label>
        <p v-if="!available.length" class="muted">先建立并确认一份目标计划，再读取恢复诊断。</p>
      </fieldset>
      <p v-if="invalid" class="muted small">{{ invalid }}</p>
      <button :class="{ primary: !diagnosis }" :disabled="busy || blocked || !!invalid" type="submit">{{ busy ? '正在读取…' : diagnosis ? '重新读取诊断' : '读取恢复诊断' }}</button>
    </form>

    <section v-if="diagnosis" class="recovery-diagnosis">
      <h2 id="recovery-diagnosis-title" tabindex="-1">恢复诊断</h2>
      <div v-if="props.diagnosis" class="secondary-actions">
        <button
          type="button" :disabled="props.busy || props.blocked"
          @click="emit('askAi', { ...props.diagnosis!.scope, recover_task_ids: [...selectedPast] })"
        >让 AI 参考这份诊断</button>
      </div>
      <section v-if="props.aiAdvice && adviceMatches" class="ai-advice" aria-labelledby="recovery-ai-advice">
        <h3 id="recovery-ai-advice">在线建议（仅供参考，未采用）</h3>
        <p class="muted small">建议策略：{{ adviceStrategy }}。它不改变任何任务状态、期限或预算，是否排入仍以本页本地诊断与可行性为准。</p>
        <ul v-if="adviceLines.length"><li v-for="(line, index) in adviceLines" :key="index">{{ line }}</li></ul>
        <p v-if="adviceCaveats.length" class="muted small">注意：{{ adviceCaveats.join('；') }}</p>
      </section>
      <p v-if="diagnosisStale" class="budget-guidance" role="status">范围、目标或保存的依据已变化，请重新读取诊断后再预览。</p>
      <template v-else>
        <p>{{ diagnosis.scope.diagnose_from }} 至 {{ diagnosis.scope.diagnose_until }} 观察 · {{ diagnosis.scope.from_date }} 至 {{ diagnosis.scope.until_date }} 重排 · {{ diagnosis.scope.goal_ids.length }} 个目标 · 已确认记录 {{ diagnosis.facts_count }} 条{{ diagnosis.facts_truncated ? '（仅显示最近的部分）' : '' }}。</p>
        <p v-if="diagnosis.undated_facts" class="muted small">另有 {{ diagnosis.undated_facts }} 条没有日期的记录，不能归入某一天。</p>

        <div v-if="diagnosis.missing_dates.length" class="recovery-missing">
          <h3>没有记录的日期（保持未知）</h3>
          <p class="muted small">这些日期在观察范围内没有所选目标的有效确认记录，不认定没有学习。</p>
          <p>{{ missingDates.join('、') }}</p>
          <div v-if="missingTotal>7" class="budget-pagination"><button :disabled="busy || missingPage===0" aria-label="前七天未知日期" @click="missingPage--">‹</button><span>{{ missingDates[0] }} 至 {{ missingDates.at(-1) }}</span><button :disabled="busy || (missingPage+1)*7>=missingTotal" aria-label="后七天未知日期" @click="missingPage++">›</button></div>
        </div>

        <div v-if="diagnosis.facts.length" class="recovery-facts">
          <h3>已确认的记录</h3>
          <ul>
            <li v-for="fact in facts" :key="fact.fact_id">
              <p>{{ fact.occurred_on }} · {{ fact.statement }}{{ fact.statement_truncated ? '…' : '' }}</p>
              <p class="muted small">{{ fact.goal_title }}<template v-if="fact.task_title"> · {{ fact.task_title }}</template> · {{ durationLabel(fact.duration_minutes) }} · {{ factStatusLabel(fact.task_status) }}</p>
              <button type="button" class="text-button" :disabled="busy" @click="requestSource(fact.record_id)">查看原文</button>
            </li>
          </ul>
          <div v-if="factsTotal>7" class="budget-pagination"><button :disabled="busy || factsPage===0" aria-label="前七条记录" @click="factsPage--">‹</button><span>第 {{ factsPage*7+1 }}–{{ Math.min((factsPage+1)*7, factsTotal) }} 条，共 {{ factsTotal }} 条</span><button :disabled="busy || (factsPage+1)*7>=factsTotal" aria-label="后七条记录" @click="factsPage++">›</button></div>
        </div>
        <p v-else class="muted">观察范围内还没有所选目标的已确认记录，过去任务保持未知。</p>

        <div v-if="diagnosis.past_tasks.length" class="recovery-past">
          <h3>之前的普通任务</h3>
          <p class="muted small">只勾选需要恢复的任务；未勾选的保持原安排，不因状态或缺记录自动判定漏做。</p>
          <label v-for="task in pastTasks" :key="task.task_id" :class="{ disabled: !task.eligible }">
            <input v-model="selectedPast" type="checkbox" :value="task.task_id" :disabled="busy || blocked || !task.eligible">
            <span><strong>{{ task.title }}</strong><small>{{ task.goal_title }} · {{ task.minutes }} 分钟 · {{ statusLabel(task.status) }}{{ task.eligible ? '' : ' · ' + (task.reason ?? '本次不可恢复') }}</small></span>
          </label>
          <div v-if="pastTotal>7" class="budget-pagination"><button :disabled="busy || pastPage===0" aria-label="前七项过去任务" @click="pastPage--">‹</button><span>第 {{ pastPage*7+1 }}–{{ Math.min((pastPage+1)*7, pastTotal) }} 项，共 {{ pastTotal }} 项</span><button :disabled="busy || (pastPage+1)*7>=pastTotal" aria-label="后七项过去任务" @click="pastPage++">›</button></div>
          <p v-if="eligiblePast.length" class="muted small">已勾选 {{ selectedPast.length }} 项需要恢复；范围内未来的普通任务会自动补钟点。</p>
        </div>

        <ul v-if="diagnosis.notes.length" class="recovery-notes"><li v-for="text in diagnosis.notes" :key="text">{{ text }}</li></ul>
        <button class="primary" :disabled="!canPrepare" @click="prepare">{{ busy ? '正在生成…' : proposal ? '重新预览恢复备选' : '预览恢复备选' }}</button>
      </template>
    </section>

    <section v-if="proposal" class="budget-review recovery-review">
      <h2 id="recovery-review-title" tabindex="-1">核对恢复备选</h2>
      <p v-if="stale" class="budget-guidance" role="status">范围、选择或保存的依据已变化，重新生成预览后才能确认。</p>
      <template v-else>
        <p v-if="proposal.state!=='pending'" class="budget-guidance">暂时没有完整且可采用的方案，全部原安排保持。请查看下方原因，调整范围或选择后再预览。</p>
        <div class="recovery-options">
          <article v-for="option in options" :key="option.option_id" class="recovery-option">
            <label><input v-model="chosen" type="radio" name="recovery-option" :value="option.option_id" :disabled="busy"><span class="recovery-option-title">{{ optionTitle(option) }}<small>{{ optionState(option.option_id) }}</small></span></label>
            <p>{{ option.description }}</p>
            <p class="muted small">完整工作量 {{ option.impact.total_minutes }} 分钟 · {{ option.impact.changed_goals }} 个目标、{{ option.impact.changed_tasks }} 项任务将调整 · {{ option.impact.preserved_tasks }} 项保持。</p>
            <template v-if="option.impact.issues.length">
              <ul class="adjustment-issues"><li v-for="(issue,index) in visibleIssues(option.option_id, option.impact.issues)" :key="index">{{ [issue.local_date, issue.title].filter(Boolean).join(' · ') }} {{ recoveryIssueLabel(issue) }}</li></ul>
              <div v-if="option.impact.issues.length>7" class="budget-pagination"><button :disabled="busy || issuePageOf(option.option_id)===0" :aria-label="`前七条诊断：${optionTitle(option)}`" @click="setIssuePage(option.option_id, issuePageOf(option.option_id)-1)">‹</button><span>第 {{ issuePageOf(option.option_id)*7+1 }}–{{ Math.min((issuePageOf(option.option_id)+1)*7, option.impact.issues.length) }} 条，共 {{ option.impact.issues.length }} 条</span><button :disabled="busy || (issuePageOf(option.option_id)+1)*7>=option.impact.issues.length" :aria-label="`后七条诊断：${optionTitle(option)}`" @click="setIssuePage(option.option_id, issuePageOf(option.option_id)+1)">›</button></div>
            </template>
          </article>
        </div>

        <template v-if="chosenOption">
          <p v-if="!adoptable(chosenOption.option_id)" class="budget-guidance" role="status">这个选项没有可采用的完整方案，只用于核对原安排与原因，不能确认。全部原安排保持。</p>
          <div class="adjustment-differences">
            <section v-for="task in visibleDiffs" :key="task.task_id"><h3>{{ task.title }} <span>{{ task.changed ? '调整' : '保持' }}</span></h3><p class="muted small">{{ task.goal_title }} · {{ task.minutes }} 分钟{{ task.reason ? ' · ' + task.reason : '' }}</p><details v-if="longAlloc(task)" class="recovery-alloc"><summary>展开完整安排（原 {{ task.before.length }} 段 / 本次 {{ task.after.length }} 段）</summary><dl><div><dt>原安排</dt><dd>{{ describe(task.before) }}</dd></div><div><dt>本次安排</dt><dd>{{ describe(task.after) }}</dd></div></dl></details><dl v-else><div><dt>原安排</dt><dd>{{ describe(task.before) }}</dd></div><div><dt>本次安排</dt><dd>{{ describe(task.after) }}</dd></div></dl></section>
          </div>
          <div v-if="diffTotal>7" class="budget-pagination"><button :disabled="busy || diffPage===0" aria-label="前七项任务调整" @click="diffPage--">‹</button><span>第 {{ diffPage*7+1 }}–{{ Math.min((diffPage+1)*7, diffTotal) }} 项，共 {{ diffTotal }} 项</span><button :disabled="busy || (diffPage+1)*7>=diffTotal" aria-label="后七项任务调整" @click="diffPage++">›</button></div>
          <details class="budget-explanation"><summary>查看日期容量与取舍依据</summary>
            <p v-for="day in visibleDays" :key="day.local_date">{{ day.local_date }}：已确认预算 {{ day.confirmed_minutes===null ? '未设置' : day.confirmed_minutes+' 分钟' }}，当天容量上限 {{ day.usable_minutes===null ? '待核对' : day.usable_minutes+' 分钟' }}，任务 {{ day.planned_minutes }} 分钟{{ day.deficit_minutes ? '，仍超出 '+day.deficit_minutes+' 分钟' : '' }}。</p>
            <div v-if="dayTotal>7" class="budget-pagination"><button :disabled="busy || dayPage===0" aria-label="恢复依据前七天" @click="dayPage--">‹</button><span>{{ visibleDays[0]?.local_date }} 至 {{ visibleDays.at(-1)?.local_date }}</span><button :disabled="busy || (dayPage+1)*7>=dayTotal" aria-label="恢复依据后七天" @click="dayPage++">›</button></div>
            <ul><li v-for="text in chosenOption.assumptions" :key="text">{{ text }}</li></ul>
          </details>
          <label v-if="adoptable(chosenOption.option_id)" class="recovery-confirm-gate"><input v-model="reviewed" type="checkbox" :disabled="busy"><span>我已核对来源、影响与取舍。</span></label>
        </template>

        <div v-if="sourceBlocked" class="budget-guidance" role="status"><p>还有 {{ sourceReviewIds.length }} 条来源未读取成功，已暂停确认；原预览保持，请重新读取来源并再次人工核对后再确认。</p><button type="button" class="text-button" :disabled="busy" @click="requestSource(sourceReviewIds[0]!)">重新读取来源</button></div>
        <p v-if="expired" class="budget-guidance" role="status">这次预览已过期，请重新预览后再确认；也可以放弃这次预览。原来源仍可查看。</p>
        <p class="muted small">确认覆盖所选范围，保留旧计划版本；不改变期限、投入时间或已确认预算。</p>
      </template>
      <div class="form-actions"><button :disabled="busy" @click="emit('reject')">放弃这次预览</button><button v-if="proposal.state==='pending' && !stale" class="primary" :disabled="!canConfirm" @click="chosen && emit('confirm', chosen)">{{ busy ? '正在保存…' : '确认这个方案' }}</button></div>
    </section>

    <section v-if="source || sourceError" class="recovery-source" aria-label="来源原文">
      <h2>来源原文</h2>
      <template v-if="sourceError">
        <p class="budget-guidance" role="status">读取来源失败：{{ sourceError }}。原预览保持，重新读取来源后再核对；这不代表来源已替代或目标、范围改变。</p>
        <button type="button" class="text-button" :disabled="busy || !sourceTarget" @click="sourceTarget && requestSource(sourceTarget)">重新读取来源</button>
      </template>
      <template v-else-if="source">
        <p v-if="source.record.superseded_by_id" class="budget-guidance" role="status">这条原文已被新版本替代，请核对后再重新读取诊断。</p>
        <p class="recovery-raw">{{ source.record.raw_text }}</p>
        <p class="muted small">{{ source.record.occurred_on ?? '发生日期未知' }}<template v-if="source.record.confirmed_fact"> · {{ source.record.confirmed_fact.statement }} · {{ durationLabel(source.record.confirmed_fact.duration_minutes) }} · {{ factStatusLabel(source.record.confirmed_fact.task_status) }}</template></p>
      </template>
      <button v-if="source && !sourceError" type="button" class="text-button" :disabled="busy || !sourceTarget" @click="sourceTarget && requestSource(sourceTarget)">重新读取来源</button>
      <button type="button" class="text-button" :disabled="busy" @click="emit('close-source')">关闭来源</button>
    </section>
  </details>
</template>

<style scoped src="../time-budget-preview.css"></style>
<style scoped>
.recovery-goals { margin: 16px 0; padding: 0; border: 0; }
.recovery-goals legend { margin-bottom: 8px; font-weight: 650; }
.recovery-goals label { display: flex; flex-direction: row; gap: 12px; align-items: flex-start; padding: 8px 0; margin: 0; }
.recovery-goals input { width: auto; margin-top: 4px; }
.recovery-goals small { display: block; color: var(--muted); }
.recovery-goals span { min-width: 0; overflow-wrap: anywhere; }
.recovery-management .budget-period { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); max-width: 600px; }
.recovery-diagnosis, .recovery-review { margin-top: 28px; }
.recovery-diagnosis h2:focus, .recovery-review h2:focus { outline: none; }
.recovery-diagnosis h3 { margin: 20px 0 8px; font-size: 1rem; }
.recovery-missing { margin-top: 16px; }
.recovery-facts ul, .recovery-notes { padding-left: 20px; }
.recovery-facts li { margin: 12px 0; padding-bottom: 12px; border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
.recovery-facts p { margin: 4px 0; }
.recovery-notes { color: var(--muted); line-height: 1.7; }
.recovery-past { margin-top: 16px; }
.recovery-past > label { display: flex; flex-direction: row; gap: 12px; align-items: flex-start; padding: 10px 0; margin: 0; border-bottom: 1px solid var(--line); }
.recovery-past > label.disabled { color: var(--muted); }
.recovery-past input { width: auto; margin-top: 4px; }
.recovery-past small { display: block; color: var(--muted); }
.recovery-past span { min-width: 0; overflow-wrap: anywhere; }
.recovery-options { display: grid; gap: 16px; margin: 16px 0; }
.recovery-option { padding: 16px; border: 1px solid var(--line); border-radius: 10px; }
.recovery-option > label { display: flex; flex-direction: row; gap: 12px; align-items: flex-start; margin: 0; }
.recovery-option input { width: auto; margin-top: 4px; }
.recovery-option-title { font-weight: 650; }
.recovery-option-title small { display: block; margin-top: 4px; color: var(--accent); font-weight: 500; }
.recovery-option p { margin: 8px 0; }
.adjustment-differences section { padding: 16px 0; border-bottom: 1px solid var(--line); }
.adjustment-differences h3 { margin: 0; overflow-wrap: anywhere; }
.adjustment-differences h3 span { font-size: 12px; font-weight: 500; color: var(--muted); margin-left: 8px; }
.adjustment-differences p { margin: 8px 0; }
.adjustment-differences dl { margin: 0; }
.adjustment-differences dl div { display: grid; grid-template-columns: 80px 1fr; gap: 12px; margin-top: 8px; }
.adjustment-differences dt { color: var(--muted); }
.adjustment-differences dd { margin: 0; overflow-wrap: anywhere; }
.adjustment-issues { padding-left: 24px; }
.adjustment-issues li { margin: 8px 0; }
.recovery-alloc { margin: 8px 0; }
.recovery-alloc > summary { cursor: pointer; color: var(--accent); padding: 4px 0; }
.recovery-alloc dl { max-height: 40vh; overflow-y: auto; }
.recovery-confirm-gate { display: flex; flex-direction: row; gap: 12px; align-items: center; margin: 20px 0 0; }
.recovery-confirm-gate input { width: auto; }
.recovery-source { margin-top: 28px; padding-top: 20px; border-top: 1px solid var(--line); }
.recovery-raw { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 40vh; overflow-y: auto; padding: 12px; background: var(--accent-soft); border-radius: 8px; }
@media (max-width: 760px) {
  .recovery-management .budget-period { grid-template-columns: 1fr; }
  .adjustment-differences dl div { grid-template-columns: 1fr; gap: 4px; }
}
</style>
