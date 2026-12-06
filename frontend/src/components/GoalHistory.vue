<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { GoalSummary } from '../api'
import type { RecordDetail } from '../record-api'
import type { AdjustmentAllocation } from '../adjustment-api'
import { datesBetween, plusDate } from '../calendar-plan'
import { durationLabel, factStatusLabel, statusLabel } from '../recovery-api'
import type { CompensationScope, HistoryDetail, HistoryList, HistoryPlanSnapshot, HistoryProposal } from '../history-api'
import { HISTORY_PAGE_SIZE, compensationStatusLabel, historyIssueLabel, strategyLabel } from '../history-api'

// 纯组件：只呈现与收集选择。列表 / 详情 / 预览 / 来源读取都由父组件负责，不发起请求、不忙等。
const props = defineProps<{
  goal: GoalSummary; today: string; busy: boolean; blocked: boolean
  list: HistoryList | null; detail: HistoryDetail | null; proposal: HistoryProposal | null
  detailStale: boolean; stale: boolean
  source: RecordDetail | null; sourceError: string; sourceReviewIds: string[]
  error: string
}>()
const emit = defineEmits<{
  load: [offset: number]
  open: [actionId: string]
  prepare: [scope: CompensationScope]
  confirm: [optionId: string]
  reject: []
  invalidate: []
  'open-source': [recordId: string]
  'close-source': []
  draft: [boolean]
}>()

const heading = '<!-- THESIS: 目标详情里按需翻看已生效操作，并在材料允许时安全补偿。 OWN-WORLD: 沿用 A 白色工作面、蓝色操作与分隔行。 STORY: 展开读历史，进入一次操作看前后只读，无后续变化直接撤销，有变化先看阻碍再选任务恢复。 FIRST VIEWPORT: 折叠入口位于任务进度之后，展开为七条短列表。 FORM: 已有目标详情的局部扩展，不新增页面或重复汇总。 -->'

const panel = ref<HTMLDetailsElement | null>(null)
const pages = ref<Record<string, number>>({})
const selected = ref<string[]>([])
const reviewed = ref(false)
const sourceTarget = ref<string | null>(null)
const now = ref(Date.now())

const pageOf = (key: string) => pages.value[key] ?? 0
const setPage = (key: string, value: number) => { pages.value = { ...pages.value, [key]: value } }
const slice = <T,>(items: T[], page: number) => items.slice(page * HISTORY_PAGE_SIZE, page * HISTORY_PAGE_SIZE + HISTORY_PAGE_SIZE)

const status = computed(() => props.detail?.goal_status ?? props.goal.status)
const statusActive = computed(() => status.value === 'active')
const archived = computed(() => status.value === 'archived')
// 已删除 / 已完成目标只读；已补偿过的操作不能重复补偿（契约第 1 / 4 节）。
const compensation = computed(() => props.detail?.action.compensation_status ?? 'none')
const compensable = computed(() => statusActive.value && compensation.value === 'none')

const maxUntil = computed(() => plusDate(props.today, 365))
function defaultUntil() {
  const deadline = props.goal.deadline && props.goal.deadline >= props.today ? props.goal.deadline : plusDate(props.today, 13)
  return deadline < maxUntil.value ? deadline : maxUntil.value
}
const from = ref(props.today), until = ref(defaultUntil())
const rangeInvalid = computed(() =>
  from.value < props.today ? '恢复范围不能早于今天。'
  : datesBetween(from.value, until.value).length ? ''
  : '请填写 1–366 天的有效恢复范围。')

const canUndo = computed(() => !!props.detail && props.detail.undo_ready && compensable.value)
const canRecover = computed(() => !!props.detail && props.detail.recover_allowed && compensable.value)
const canPrepareUndo = computed(() => canUndo.value && !props.busy && !props.blocked && !props.detailStale)
const canPrepareRecover = computed(() => canRecover.value && !props.busy && !props.blocked && !props.detailStale && !rangeInvalid.value)

const options = computed(() => props.proposal?.options ?? [])
const chosenOption = computed(() => options.value.find(item => item.option_id === chosen.value) ?? null)
const defaultOption = (proposal: HistoryProposal | null) =>
  proposal?.options.find(item => item.impact.complete && item.impact.changed_tasks > 0) ?? proposal?.options[0] ?? null
const chosen = ref<string | null>(defaultOption(props.proposal)?.option_id ?? null)

// 过期按本机时间随时间更新，不只在初次计算时判断。
const expired = computed(() => !!props.proposal?.expires_at && Date.parse(props.proposal.expires_at) <= now.value)
// 来源读取失败的待核对身份由父级保留；关闭 / 换来源 / 重预览都不能解除（契约第 4 节）。
const sourceBlocked = computed(() => props.sourceReviewIds.length > 0)
const adoptable = (optionId: string) => {
  const item = options.value.find(option => option.option_id === optionId)
  return !!item && item.impact.complete && item.impact.changed_tasks > 0
}
const canConfirm = computed(() => {
  const item = chosenOption.value
  return !!item && props.proposal?.state === 'pending' && !props.stale && !props.detailStale && !expired.value
    && !sourceBlocked.value && compensable.value && !props.blocked && reviewed.value && !props.busy
    && item.impact.complete && item.impact.changed_tasks > 0
})

const items = computed(() => props.list?.items ?? [])
const offset = computed(() => props.list?.offset ?? 0)
const tasks = computed(() => slice(props.detail?.tasks ?? [], pageOf('tasks')))
const sources = computed(() => slice(props.detail?.sources ?? [], pageOf('sources')))
const blockers = computed(() => slice(props.detail?.blockers ?? [], pageOf('blockers')))
const tasksTotal = computed(() => props.detail?.tasks.length ?? 0)
const sourcesTotal = computed(() => props.detail?.sources.length ?? 0)
const blockersTotal = computed(() => props.detail?.blockers.length ?? 0)
const differences = computed(() => [...(chosenOption.value?.impact.tasks ?? [])].sort((a, b) =>
  Number(b.changed) - Number(a.changed) || a.goal_title.localeCompare(b.goal_title, 'zh-CN') || a.title.localeCompare(b.title, 'zh-CN')))
const diffTotal = computed(() => differences.value.length)
const dayTotal = computed(() => chosenOption.value?.impact.days.length ?? 0)
const issueTotal = computed(() => chosenOption.value?.impact.issues.length ?? 0)
const visibleDiffs = computed(() => slice(differences.value, pageOf('diff')))
const visibleDays = computed(() => slice(chosenOption.value?.impact.days ?? [], pageOf('days')))
const visibleIssues = computed(() => slice(chosenOption.value?.impact.issues ?? [], pageOf('issues')))

// 历史快照按需只读：只整理名称 / 标准 / 当时任务与安排，不输出原始 JSON，也不伪造当时完成状态。
function snapshotView(snapshot: HistoryPlanSnapshot) {
  return {
    title: snapshot.goal?.title ?? '', criteria: snapshot.goal?.success_criteria ?? '',
    tasks: (snapshot.tasks ?? []).map(task => ({ title: task.title, minutes: task.estimated_minutes, due: task.due_on })),
    allocations: [...(snapshot.allocations ?? [])].sort((a, b) => a.local_date.localeCompare(b.local_date) || a.order - b.order),
  }
}
const versionViews = computed(() => (props.detail?.versions ?? []).map(pair => {
  const afterView = snapshotView(pair.after.snapshot)
  const beforeView = pair.before ? snapshotView(pair.before.snapshot) : null
  const aTasksKey = `st:${pair.after.id}`, aAllocKey = `sa:${pair.after.id}`
  const bTasksKey = pair.before ? `sb:${pair.before.id}` : '', bAllocKey = pair.before ? `sc:${pair.before.id}` : ''
  return {
    goal_id: pair.goal_id, goal_title: pair.goal_title,
    after: pair.after, afterVersion: pair.after.version, afterView,
    afterTasks: slice(afterView.tasks, pageOf(aTasksKey)), afterTasksTotal: afterView.tasks.length,
    afterAlloc: slice(afterView.allocations, pageOf(aAllocKey)), afterAllocTotal: afterView.allocations.length,
    aTasksKey, aAllocKey,
    hasBefore: !!pair.before, before: pair.before, beforeVersion: pair.before?.version ?? null, beforeView,
    beforeTasks: beforeView ? slice(beforeView.tasks, pageOf(bTasksKey)) : [], beforeTasksTotal: beforeView?.tasks.length ?? 0,
    beforeAlloc: beforeView ? slice(beforeView.allocations, pageOf(bAllocKey)) : [], beforeAllocTotal: beforeView?.allocations.length ?? 0,
    bTasksKey, bAllocKey,
  }
}))
const versions = computed(() => slice(versionViews.value, pageOf('versions')))
const versionsTotal = computed(() => versionViews.value.length)

const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
function describe(items: AdjustmentAllocation[]) {
  if (!items.length) return '本次没有安排'
  return items.map(item => item.local_date + ' · ' + item.planned_minutes + ' 分钟 · '
    + (item.start_minute != null ? clock(item.start_minute) + '–' + clock(item.end_minute!) : item.start_minute === null ? '时段待核对' : '按日安排')).join('；')
}
const allocLine = (item: AdjustmentAllocation) => describe([item])
const longAlloc = (task: { historical_before: AdjustmentAllocation[]; current: AdjustmentAllocation[]; historical_after: AdjustmentAllocation[] }) =>
  task.historical_before.length > 3 || task.current.length > 3 || task.historical_after.length > 3
const time = (value: string) => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short' })
// 来源状态区分：当前有效 / 已被替代 / 当前失效 / 无已确认事实（第 06 项）。
const sourceState = (item: { fact_id: string | null; current_valid: boolean; superseded: boolean }) =>
  item.superseded ? '原文已被新版本替代' : !item.current_valid ? '当前已失效' : item.fact_id ? '当前有效' : '无已确认事实'

// 恢复选择 / 未来范围构成草稿；明确退出时回到默认并报 false（契约第 4 节）。
const drafting = computed(() => selected.value.length > 0 || from.value !== props.today || until.value !== defaultUntil())
watch(drafting, value => emit('draft', value), { immediate: true })

function requestSource(recordId: string) { sourceTarget.value = recordId; emit('open-source', recordId) }
function loadFirst() { if (!props.busy && !props.blocked) emit('load', 0) }
function retry() { if (!props.busy) emit('load', offset.value) }
function turn(step: number) { if (!props.busy) emit('load', Math.max(0, offset.value + step * HISTORY_PAGE_SIZE)) }
function prepareUndo() { if (canPrepareUndo.value) emit('prepare', { mode: 'undo' }) }
function prepareRecover() {
  if (canPrepareRecover.value) emit('prepare', { mode: 'recover', from_date: from.value, until_date: until.value, recover_task_ids: [...selected.value] })
}
function exitDraft() {
  selected.value = []; from.value = props.today; until.value = defaultUntil()
}

// 换一次操作或材料依据变化时清掉旧恢复授权；相同 basis 重读保留明确选择。
watch(() => `${props.detail?.action.action_id ?? ''}|${props.detail?.basis_digest ?? ''}`, (value, oldValue) => {
  if (value === oldValue) return
  selected.value = []; reviewed.value = false; chosen.value = null; pages.value = {}
  from.value = props.today; until.value = defaultUntil()
})
watch(() => props.proposal?.id, value => {
  if (!value) return
  chosen.value = defaultOption(props.proposal)?.option_id ?? null; reviewed.value = false; pages.value = {}
})
// 只有用户改变恢复范围才让已有预览失效；选项 / 新预览 / 来源 / 陈旧只清人工复核，不把新依据标为陈旧。
watch(() => `${selected.value.join(',')}|${from.value}|${until.value}`, () => {
  reviewed.value = false
  if (props.proposal) emit('invalidate')
})
watch(() => `${chosen.value ?? ''}|${props.proposal?.id ?? ''}|${props.stale}|${props.detailStale}|${props.sourceError}|${props.sourceReviewIds.join(',')}`, () => {
  reviewed.value = false
})
watch(() => props.detail?.action.action_id, async value => {
  if (!value) return
  if (panel.value) panel.value.open = true
  await nextTick()
  document.getElementById('history-detail-title')?.focus({ preventScroll: true })
})

let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => { timer = setInterval(() => { now.value = Date.now() }, 30000) })
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>

<template>
  <div hidden v-html="heading"></div>
  <details ref="panel" class="history-workspace">
    <summary class="history-toggle">操作历史 <span class="muted small">{{ list ? `${list.total} 次已生效操作` : '按需读取' }}</span></summary>
    <div class="history-content">
      <p class="muted">查看这个目标已生效的操作与前后计划。历史快照只读，不代表当前安排；撤销只在材料允许时提供。</p>
      <p v-if="archived" class="muted small">已删除目标的历史只读，不能生成补偿。</p>

      <button v-if="!list" class="primary" :disabled="busy || blocked" @click="loadFirst">{{ busy ? '正在读取…' : '读取历史' }}</button>
      <template v-if="error">
        <p class="history-warning" role="status">{{ error }}（读取失败，保持已读到的内容，不代表没有历史记录。）</p>
        <button type="button" class="text-button" :disabled="busy" @click="retry">{{ list ? '重试读取这一页' : '重试读取历史' }}</button>
      </template>

      <template v-if="list">
        <p v-if="list.goal_title" class="muted small">{{ list.goal_title }} · 共 {{ list.total }} 次已生效操作</p>
        <button type="button" class="text-button" :disabled="busy || blocked" @click="emit('load', offset)">重新读取历史</button>
        <p v-if="!list.total" class="muted">还没有可查的已生效操作；被放弃的预览不计入历史。</p>
        <ul class="history-list">
          <li v-for="item in items" :key="item.action_id">
            <button class="history-row" :disabled="busy" @click="emit('open', item.action_id)">
              <strong>{{ item.label }}</strong>
              <span class="muted small">{{ time(item.created_at) }} · 变更序号 {{ item.revision_before }} → {{ item.revision_after }} · {{ item.changed_tasks }} 项任务</span>
              <span v-if="item.reason" class="muted small">{{ item.reason }}</span>
              <span v-if="item.compensation_status !== 'none'" class="history-tag">{{ compensationStatusLabel(item.compensation_status) }}</span>
              <span v-else-if="item.supports_compensation" class="history-tag history-tag-open">可补偿</span>
            </button>
          </li>
        </ul>
        <nav v-if="list.total > HISTORY_PAGE_SIZE" class="history-pager" aria-label="历史分页">
          <button :disabled="busy || offset === 0" @click="turn(-1)">上一页</button>
          <span>第 {{ offset + 1 }}–{{ Math.min(offset + HISTORY_PAGE_SIZE, list.total) }} 条，共 {{ list.total }} 条</span>
          <button :disabled="busy || offset + HISTORY_PAGE_SIZE >= list.total" @click="turn(1)">下一页</button>
        </nav>
      </template>

      <section v-if="detail" class="history-detail">
        <h3 id="history-detail-title" tabindex="-1">{{ detail.action.label }}</h3>
        <p class="muted small">{{ time(detail.action.created_at) }} · 变更序号 {{ detail.action.revision_before }} → {{ detail.action.revision_after }} · {{ detail.action.changed_tasks }} 项任务</p>
        <p v-if="detail.action.reason" class="muted small">{{ detail.action.reason }}</p>
        <p v-if="detail.action.compensation_status !== 'none'" class="history-warning" role="status">这次操作已经{{ compensationStatusLabel(detail.action.compensation_status) }}，不能重复补偿；历史仍可查看。</p>
        <p v-if="detailStale" class="history-warning" role="status">这项操作或材料已变化，请重新读取历史后再核对。</p>

        <template v-else>
          <h4>前后计划（只读）</h4>
          <div v-if="!versionsTotal" class="muted small">这次操作没有可读的计划版本。</div>
          <details v-for="version in versions" :key="version.after.id" class="history-version">
            <summary>{{ version.goal_title }} · {{ version.hasBefore ? `v${version.beforeVersion} → v${version.afterVersion}` : `首个版本 v${version.afterVersion}` }}</summary>
            <p class="muted small">{{ time(version.after.created_at) }} · {{ version.after.reason }}</p>

            <h5>这次操作后的计划（v{{ version.afterVersion }}）</h5>
            <p><strong>{{ version.afterView.title }}</strong></p>
            <p class="muted small">完成标准：{{ version.afterView.criteria || '未填写' }}</p>
            <h6>当时任务（{{ version.afterTasksTotal }}）</h6>
            <ul v-if="version.afterTasksTotal" class="history-snapshot">
              <li v-for="task in version.afterTasks" :key="task.title">{{ task.title }} · 计划 {{ task.minutes }} 分钟 · 期限 {{ task.due ?? '不指定日期' }}</li>
            </ul>
            <p v-else class="muted small">当时没有任务。</p>
            <nav v-if="version.afterTasksTotal > HISTORY_PAGE_SIZE" class="history-pager" :aria-label="`当时任务分页 v${version.afterVersion}`">
              <button :disabled="busy || pageOf(version.aTasksKey) === 0" @click="setPage(version.aTasksKey, pageOf(version.aTasksKey) - 1)">上一页</button>
              <span>第 {{ pageOf(version.aTasksKey) * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf(version.aTasksKey) + 1) * HISTORY_PAGE_SIZE, version.afterTasksTotal) }} 项，共 {{ version.afterTasksTotal }} 项</span>
              <button :disabled="busy || (pageOf(version.aTasksKey) + 1) * HISTORY_PAGE_SIZE >= version.afterTasksTotal" @click="setPage(version.aTasksKey, pageOf(version.aTasksKey) + 1)">下一页</button>
            </nav>
            <h6>当时安排（{{ version.afterAllocTotal }} 段）</h6>
            <p v-if="!version.afterAllocTotal" class="muted small">这次操作后没有按日安排。</p>
            <ul v-else class="history-snapshot">
              <li v-for="(item, index) in version.afterAlloc" :key="index">{{ allocLine(item) }}</li>
            </ul>
            <nav v-if="version.afterAllocTotal > HISTORY_PAGE_SIZE" class="history-pager" :aria-label="`当时安排分页 v${version.afterVersion}`">
              <button :disabled="busy || pageOf(version.aAllocKey) === 0" @click="setPage(version.aAllocKey, pageOf(version.aAllocKey) - 1)">上一页</button>
              <span>第 {{ pageOf(version.aAllocKey) * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf(version.aAllocKey) + 1) * HISTORY_PAGE_SIZE, version.afterAllocTotal) }} 段，共 {{ version.afterAllocTotal }} 段</span>
              <button :disabled="busy || (pageOf(version.aAllocKey) + 1) * HISTORY_PAGE_SIZE >= version.afterAllocTotal" @click="setPage(version.aAllocKey, pageOf(version.aAllocKey) + 1)">下一页</button>
            </nav>

            <details v-if="version.hasBefore" class="history-version-before">
              <summary>查看这次操作前的计划（v{{ version.beforeVersion }}）</summary>
              <p class="muted small" v-if="version.before">{{ time(version.before.created_at) }} · {{ version.before.reason }}</p>
              <p v-if="version.beforeView"><strong>{{ version.beforeView.title }}</strong></p>
              <p class="muted small">完成标准：{{ version.beforeView?.criteria || '未填写' }}</p>
              <h6>当时任务（{{ version.beforeTasksTotal }}）</h6>
              <ul v-if="version.beforeTasksTotal" class="history-snapshot">
                <li v-for="task in version.beforeTasks" :key="task.title">{{ task.title }} · 计划 {{ task.minutes }} 分钟 · 期限 {{ task.due ?? '不指定日期' }}</li>
              </ul>
              <p v-else class="muted small">当时没有任务。</p>
              <nav v-if="version.beforeTasksTotal > HISTORY_PAGE_SIZE" class="history-pager" :aria-label="`变更前任务分页 v${version.beforeVersion}`">
                <button :disabled="busy || pageOf(version.bTasksKey) === 0" @click="setPage(version.bTasksKey, pageOf(version.bTasksKey) - 1)">上一页</button>
                <span>第 {{ pageOf(version.bTasksKey) * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf(version.bTasksKey) + 1) * HISTORY_PAGE_SIZE, version.beforeTasksTotal) }} 项，共 {{ version.beforeTasksTotal }} 项</span>
                <button :disabled="busy || (pageOf(version.bTasksKey) + 1) * HISTORY_PAGE_SIZE >= version.beforeTasksTotal" @click="setPage(version.bTasksKey, pageOf(version.bTasksKey) + 1)">下一页</button>
              </nav>
              <h6>当时安排（{{ version.beforeAllocTotal }} 段）</h6>
              <p v-if="!version.beforeAllocTotal" class="muted small">变更前没有按日安排。</p>
              <ul v-else class="history-snapshot">
                <li v-for="(item, index) in version.beforeAlloc" :key="index">{{ allocLine(item) }}</li>
              </ul>
              <nav v-if="version.beforeAllocTotal > HISTORY_PAGE_SIZE" class="history-pager" :aria-label="`变更前安排分页 v${version.beforeVersion}`">
                <button :disabled="busy || pageOf(version.bAllocKey) === 0" @click="setPage(version.bAllocKey, pageOf(version.bAllocKey) - 1)">上一页</button>
                <span>第 {{ pageOf(version.bAllocKey) * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf(version.bAllocKey) + 1) * HISTORY_PAGE_SIZE, version.beforeAllocTotal) }} 段，共 {{ version.beforeAllocTotal }} 段</span>
                <button :disabled="busy || (pageOf(version.bAllocKey) + 1) * HISTORY_PAGE_SIZE >= version.beforeAllocTotal" @click="setPage(version.bAllocKey, pageOf(version.bAllocKey) + 1)">下一页</button>
              </nav>
            </details>
            <p v-else class="muted small">这次操作前没有更早的计划版本记录。</p>
          </details>
          <nav v-if="versionsTotal > HISTORY_PAGE_SIZE" class="history-pager" aria-label="前后计划分页">
            <button :disabled="busy || pageOf('versions') === 0" @click="setPage('versions', pageOf('versions') - 1)">上一页</button>
            <span>第 {{ pageOf('versions') * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf('versions') + 1) * HISTORY_PAGE_SIZE, versionsTotal) }} 项，共 {{ versionsTotal }} 项</span>
            <button :disabled="busy || (pageOf('versions') + 1) * HISTORY_PAGE_SIZE >= versionsTotal" @click="setPage('versions', pageOf('versions') + 1)">下一页</button>
          </nav>

          <h4>这次操作改变的任务</h4>
          <p class="muted small">当前状态为现在的情况；变更前后为当时安排。恢复只移动你明确勾选、且当前仍可移动的任务。</p>
          <div v-if="!tasksTotal" class="muted small">没有可读的任务变化。</div>
          <ul class="history-tasks">
            <li v-for="task in tasks" :key="task.task_id">
              <strong>{{ task.title }}</strong>
              <span class="muted small">{{ task.goal_title }} · 当前状态 {{ statusLabel(task.status) }}</span>
              <label v-if="canRecover" class="history-check">
                <input v-model="selected" type="checkbox" :value="task.task_id" :disabled="busy || blocked || !task.eligible">
                <span>需要恢复这项</span>
              </label>
              <span v-if="!task.eligible && task.reason" class="muted small">不可选：{{ task.reason }}</span>
              <details v-if="longAlloc(task)" class="history-alloc">
                <summary>展开完整安排</summary>
                <dl><div><dt>变更前</dt><dd>{{ describe(task.historical_before) }}</dd></div><div><dt>变更后</dt><dd>{{ describe(task.historical_after) }}</dd></div><div><dt>当前</dt><dd>{{ describe(task.current) }}</dd></div></dl>
              </details>
              <dl v-else><div><dt>变更前</dt><dd>{{ describe(task.historical_before) }}</dd></div><div><dt>变更后</dt><dd>{{ describe(task.historical_after) }}</dd></div><div><dt>当前</dt><dd>{{ describe(task.current) }}</dd></div></dl>
            </li>
          </ul>
          <nav v-if="tasksTotal > HISTORY_PAGE_SIZE" class="history-pager" aria-label="任务变化分页">
            <button :disabled="busy || pageOf('tasks') === 0" @click="setPage('tasks', pageOf('tasks') - 1)">上一页</button>
            <span>第 {{ pageOf('tasks') * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf('tasks') + 1) * HISTORY_PAGE_SIZE, tasksTotal) }} 项，共 {{ tasksTotal }} 项</span>
            <button :disabled="busy || (pageOf('tasks') + 1) * HISTORY_PAGE_SIZE >= tasksTotal" @click="setPage('tasks', pageOf('tasks') + 1)">下一页</button>
          </nav>

          <template v-if="sourcesTotal">
            <h4>相关确认来源</h4>
            <ul class="history-sources">
              <li v-for="source in sources" :key="source.record_id + (source.fact_id ?? '')">
                <p>{{ source.statement ?? '（无摘要）' }}</p>
                <p class="muted small">{{ source.occurred_on ?? '日期未知' }} · <span class="history-tag">{{ sourceState(source) }}</span></p>
                <button type="button" class="text-button" :disabled="busy" @click="requestSource(source.record_id)">查看当时原文</button>
              </li>
            </ul>
            <p v-if="detail.sources_truncated" class="muted small">仅显示最近 {{ sourcesTotal }} 条，共 {{ detail.sources_count }} 条。</p>
            <nav v-if="sourcesTotal > HISTORY_PAGE_SIZE" class="history-pager" aria-label="来源分页">
              <button :disabled="busy || pageOf('sources') === 0" @click="setPage('sources', pageOf('sources') - 1)">上一页</button>
              <span>第 {{ pageOf('sources') * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf('sources') + 1) * HISTORY_PAGE_SIZE, sourcesTotal) }} 条，共 {{ sourcesTotal }} 条</span>
              <button :disabled="busy || (pageOf('sources') + 1) * HISTORY_PAGE_SIZE >= sourcesTotal" @click="setPage('sources', pageOf('sources') + 1)">下一页</button>
            </nav>
          </template>

          <template v-if="blockersTotal">
            <h4>后续变化</h4>
            <p class="muted small">这些变化发生在这次操作之后，不能直接撤销。请先核对阻碍，再决定按当前情况恢复。</p>
            <ul class="history-blockers">
              <li v-for="(blocker, index) in blockers" :key="index">{{ blocker.message }}<span v-if="blocker.local_date" class="muted small">（{{ blocker.local_date }}）</span></li>
            </ul>
            <p v-if="detail.blockers_truncated" class="muted small">仅显示前 {{ blockersTotal }} 条，共 {{ detail.blockers_count }} 条。</p>
            <nav v-if="blockersTotal > HISTORY_PAGE_SIZE" class="history-pager" aria-label="阻碍分页">
              <button :disabled="busy || pageOf('blockers') === 0" @click="setPage('blockers', pageOf('blockers') - 1)">上一页</button>
              <span>第 {{ pageOf('blockers') * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf('blockers') + 1) * HISTORY_PAGE_SIZE, blockersTotal) }} 条，共 {{ blockersTotal }} 条</span>
              <button :disabled="busy || (pageOf('blockers') + 1) * HISTORY_PAGE_SIZE >= blockersTotal" @click="setPage('blockers', pageOf('blockers') + 1)">下一页</button>
            </nav>
          </template>

          <section v-if="!statusActive" class="history-actions">
            <p class="muted small" role="status">这个目标{{ archived ? '已删除' : '已完成' }}，历史只读，不提供撤销或恢复。</p>
          </section>
          <section v-else-if="compensation !== 'none'" class="history-actions">
            <p class="muted small" role="status">这次操作已经{{ compensationStatusLabel(compensation) }}，不能重复补偿；历史仍可查看。</p>
          </section>
          <section v-else class="history-actions">
            <template v-if="canUndo">
              <h4>直接撤销</h4>
              <p class="muted small">这次操作之后没有后续变化，可以预览撤销安排。仍需核对当前容量、日期与时刻；确认只追加新版本，旧历史与事实保留。</p>
              <button class="primary" :disabled="!canPrepareUndo" @click="prepareUndo">{{ busy ? '正在生成…' : '预览直接撤销' }}</button>
            </template>
            <template v-if="canRecover">
              <h4>按当前情况恢复</h4>
              <p class="muted small">勾选要恢复的任务并选择未来范围；只会移动这些任务，其余当前安排、事实与预算保持。</p>
              <div class="history-range">
                <label>恢复起始<input v-model="from" type="date" :min="today" :max="until" :disabled="busy || blocked"></label>
                <label>恢复结束<input v-model="until" type="date" :min="from" :max="maxUntil" :disabled="busy || blocked"></label>
              </div>
              <p v-if="rangeInvalid" class="muted small">{{ rangeInvalid }}</p>
              <p class="muted small">已勾选 {{ selected.length }} 项；未勾选的任务保持当前安排。</p>
              <div class="history-actions-row">
                <button class="primary" :disabled="!canPrepareRecover" @click="prepareRecover">{{ busy ? '正在生成…' : '预览恢复方案' }}</button>
                <button v-if="drafting" type="button" :disabled="busy" @click="exitDraft">退出恢复草稿</button>
              </div>
            </template>
            <p v-if="!canUndo && !canRecover" class="muted small" role="status">这次操作暂不支持自动补偿；可以查看前后计划与来源，或按当前情况重新安排。</p>
          </section>

          <section v-if="proposal" class="history-review">
            <h4>核对补偿方案</h4>
            <p v-if="stale" class="history-warning" role="status">范围、选择或材料已变化，重新生成预览后才能确认。</p>
            <template v-else>
              <p v-if="proposal.state !== 'pending'" class="history-warning">暂时没有完整且可采用的方案，全部当前安排保持。请查看下方原因后调整选择或范围。</p>
              <div class="history-options">
                <article v-for="option in options" :key="option.option_id" class="history-option">
                  <label>
                    <input v-model="chosen" type="radio" name="history-option" :value="option.option_id" :disabled="busy">
                    <span class="history-option-title">{{ option.title || strategyLabel(option.changes.strategy) }}<small>{{ !option.impact.complete ? '未找到完整方案' : option.impact.changed_tasks ? '可采用' : '无需变化' }}</small></span>
                  </label>
                  <p>{{ option.description }}</p>
                  <p class="muted small">{{ strategyLabel(option.changes.strategy) }} · 完整工作量 {{ option.impact.total_minutes }} 分钟 · {{ option.impact.changed_goals }} 个目标、{{ option.impact.changed_tasks }} 项任务将调整 · {{ option.impact.preserved_tasks }} 项保持。</p>
                  <p v-if="option.impact.issues.length" class="muted small">{{ option.impact.issues.length }} 条诊断：选中方案后，在下方“查看日期容量与取舍依据”逐页核对。</p>
                  <p v-if="option.impact.blockers.length" class="muted small">{{ option.impact.blockers.length }} 条后续变化：在上方“后续变化”逐页核对。</p>
                </article>
              </div>

              <template v-if="chosenOption">
                <p v-if="!adoptable(chosenOption.option_id)" class="history-warning" role="status">这个方案没有可采用的完整结果，只用于核对原因，不能确认。</p>
                <div class="history-differences">
                  <section v-for="task in visibleDiffs" :key="task.task_id">
                    <h5>{{ task.title }} <span>{{ task.changed ? '调整' : '保持' }}</span></h5>
                    <p class="muted small">{{ task.goal_title }} · {{ task.minutes }} 分钟{{ task.reason ? ' · ' + task.reason : '' }}</p>
                    <details v-if="task.before.length > 3 || task.after.length > 3" class="history-alloc"><summary>展开完整安排</summary><dl><div><dt>当前</dt><dd>{{ describe(task.before) }}</dd></div><div><dt>拟采用</dt><dd>{{ describe(task.after) }}</dd></div></dl></details>
                    <dl v-else><div><dt>当前</dt><dd>{{ describe(task.before) }}</dd></div><div><dt>拟采用</dt><dd>{{ describe(task.after) }}</dd></div></dl>
                  </section>
                </div>
                <nav v-if="diffTotal > HISTORY_PAGE_SIZE" class="history-pager" aria-label="任务差异分页">
                  <button :disabled="busy || pageOf('diff') === 0" @click="setPage('diff', pageOf('diff') - 1)">上一页</button>
                  <span>第 {{ pageOf('diff') * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf('diff') + 1) * HISTORY_PAGE_SIZE, diffTotal) }} 项，共 {{ diffTotal }} 项</span>
                  <button :disabled="busy || (pageOf('diff') + 1) * HISTORY_PAGE_SIZE >= diffTotal" @click="setPage('diff', pageOf('diff') + 1)">下一页</button>
                </nav>
                <details class="history-explanation">
                  <summary>查看日期容量与取舍依据</summary>
                  <p v-for="day in visibleDays" :key="day.local_date">{{ day.local_date }}：已确认预算 {{ day.confirmed_minutes === null ? '未设置' : day.confirmed_minutes + ' 分钟' }}，当天容量上限 {{ day.usable_minutes === null ? '待核对' : day.usable_minutes + ' 分钟' }}，任务 {{ day.planned_minutes }} 分钟{{ day.deficit_minutes ? '，仍超出 ' + day.deficit_minutes + ' 分钟' : '' }}。</p>
                  <nav v-if="dayTotal > HISTORY_PAGE_SIZE" class="history-pager" aria-label="日期分页">
                    <button :disabled="busy || pageOf('days') === 0" @click="setPage('days', pageOf('days') - 1)">上一页</button>
                    <span>{{ visibleDays[0]?.local_date }} 至 {{ visibleDays.at(-1)?.local_date }}</span>
                    <button :disabled="busy || (pageOf('days') + 1) * HISTORY_PAGE_SIZE >= dayTotal" @click="setPage('days', pageOf('days') + 1)">下一页</button>
                  </nav>
                  <nav v-if="issueTotal > HISTORY_PAGE_SIZE" class="history-pager" aria-label="诊断分页">
                    <button :disabled="busy || pageOf('issues') === 0" @click="setPage('issues', pageOf('issues') - 1)">上一页</button>
                    <span>第 {{ pageOf('issues') * HISTORY_PAGE_SIZE + 1 }}–{{ Math.min((pageOf('issues') + 1) * HISTORY_PAGE_SIZE, issueTotal) }} 条，共 {{ issueTotal }} 条</span>
                    <button :disabled="busy || (pageOf('issues') + 1) * HISTORY_PAGE_SIZE >= issueTotal" @click="setPage('issues', pageOf('issues') + 1)">下一页</button>
                  </nav>
                  <ul class="history-issues"><li v-for="(issue, index) in visibleIssues" :key="index">{{ historyIssueLabel(issue) }}</li></ul>
                  <ul class="history-assumptions"><li v-for="text in chosenOption.assumptions" :key="text">{{ text }}</li></ul>
                </details>
                <label v-if="adoptable(chosenOption.option_id)" class="history-review-gate"><input v-model="reviewed" type="checkbox" :disabled="busy"><span>我已核对来源、影响与取舍。</span></label>
              </template>

              <p v-if="sourceBlocked" class="history-warning" role="status">还有来源没有成功读回，已暂停确认；请重新读取来源并再次人工核对后再确认。</p>
              <p v-if="expired" class="history-warning" role="status">这次预览已过期，请重新预览后再确认；也可以放弃这次预览。</p>
            </template>
            <div class="history-actions-row">
              <button :disabled="busy" @click="emit('reject')">放弃这次预览</button>
              <button v-if="proposal.state === 'pending' && !stale" class="primary" :disabled="!canConfirm" @click="chosen && emit('confirm', chosen)">{{ busy ? '正在保存…' : '确认这个方案' }}</button>
            </div>
            <p class="muted small">确认只追加新版本与补偿记录，不改写旧历史、已保存事实、阶段验收或预算。</p>
          </section>
        </template>
      </section>

      <section v-if="source || sourceError" class="history-source" aria-label="来源原文">
        <h4>来源原文</h4>
        <template v-if="sourceError">
          <p class="history-warning" role="status">读取来源失败：{{ sourceError }}。这不代表来源被替代或材料发生变化。</p>
          <button type="button" class="text-button" :disabled="busy || !sourceTarget" @click="sourceTarget && requestSource(sourceTarget)">重新读取来源</button>
        </template>
        <template v-else-if="source">
          <p v-if="source.record.superseded_by_id" class="history-warning" role="status">这条原文已被新版本替代，请核对后再重新读取历史。</p>
          <p class="history-raw">{{ source.record.raw_text }}</p>
          <p class="muted small">{{ source.record.occurred_on ?? '发生日期未知' }}<template v-if="source.record.confirmed_fact"> · {{ source.record.confirmed_fact.statement }} · {{ durationLabel(source.record.confirmed_fact.duration_minutes) }} · {{ factStatusLabel(source.record.confirmed_fact.task_status) }}</template></p>
        </template>
        <button type="button" class="text-button" :disabled="busy" @click="emit('close-source')">关闭来源</button>
      </section>
    </div>
  </details>
</template>

<style scoped>
.history-workspace { border-top: 1px solid var(--line); margin-top: 32px; padding-top: 20px; }
.history-toggle { font-size: 15px; font-weight: 600; }
.history-toggle > span { font-weight: 400; margin-left: 8px; }
.history-content { margin-top: 24px; max-width: 72ch; overflow-wrap: anywhere; }
.history-content h3 { font-size: 20px; margin: 0 0 12px; }
.history-content h3:focus { outline: none; }
.history-content h4 { font-size: 16px; margin: 28px 0 12px; }
.history-content h5 { font-size: 14px; margin: 16px 0 8px; }
.history-content h6 { font-size: 13px; margin: 12px 0 6px; color: var(--muted); }
.history-warning { color: #775218; background: #fff6e8; border-radius: 8px; padding: 12px 16px; line-height: 1.6; }
.history-list, .history-snapshot, .history-tasks, .history-sources, .history-blockers, .history-issues, .history-assumptions { list-style: none; margin: 16px 0; padding: 0; }
.history-list li, .history-tasks li, .history-sources li, .history-blockers li, .history-differences section { border-bottom: 1px solid var(--line); padding: 16px 0; }
.history-snapshot li { padding: 4px 0; border-bottom: 1px solid var(--line); }
.history-row { width: 100%; display: grid; gap: 4px; text-align: left; border: 0; border-radius: 0; background: #fff; padding: 12px 0; }
.history-row:hover:not(:disabled) { background: #f6f9ff; }
.history-row strong { font-size: 15px; }
.history-tag { display: inline-block; font-size: 12px; color: var(--muted); border: 1px solid var(--line); border-radius: 999px; padding: 1px 10px; }
.history-tag-open { color: var(--accent); border-color: #b9cae2; }
.history-pager { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin: 16px 0; font-size: 13px; color: var(--muted); }
.history-version { border: 1px solid var(--line); border-radius: 10px; padding: 12px 16px; margin: 12px 0; }
.history-version > summary { cursor: pointer; font-weight: 600; }
.history-version-before { margin-top: 12px; padding-top: 8px; border-top: 1px dashed var(--line); }
.history-check, .history-review-gate { display: flex; flex-direction: row; gap: 10px; align-items: flex-start; margin: 8px 0; font-weight: 400; }
.history-check input, .history-review-gate input { width: auto; margin-top: 3px; }
.history-tasks dl, .history-differences dl { margin: 8px 0 0; }
.history-tasks dl div, .history-differences dl div { display: grid; grid-template-columns: 72px 1fr; gap: 12px; margin-top: 8px; }
.history-tasks dt, .history-differences dt { color: var(--muted); }
.history-tasks dd, .history-differences dd { margin: 0; }
.history-alloc { margin: 8px 0; }
.history-alloc > summary { cursor: pointer; color: var(--accent); }
.history-alloc dl { max-height: 40vh; overflow-y: auto; }
.history-blockers li { color: #775218; }
.history-range { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; max-width: 520px; margin: 16px 0; }
.history-range label { display: grid; gap: 8px; margin: 0; }
.history-actions-row { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin: 20px 0; }
.history-options { display: grid; gap: 16px; margin: 16px 0; }
.history-option { border: 1px solid var(--line); border-radius: 10px; padding: 16px; }
.history-option > label { display: flex; flex-direction: row; gap: 10px; align-items: flex-start; margin: 0; }
.history-option input { width: auto; margin-top: 3px; }
.history-option-title { font-weight: 650; }
.history-option-title small { display: block; margin-top: 4px; color: var(--accent); font-weight: 500; }
.history-option p { margin: 8px 0; }
.history-differences h5 span { font-size: 12px; font-weight: 500; color: var(--muted); margin-left: 8px; }
.history-explanation > summary { cursor: pointer; padding: 8px 0; color: var(--accent); }
.history-source { margin-top: 28px; padding-top: 20px; border-top: 1px solid var(--line); }
.history-raw { white-space: pre-wrap; max-height: 40vh; overflow-y: auto; padding: 12px; background: var(--accent-soft); border-radius: 8px; }
@media (max-width: 760px) {
  .history-content { max-width: 100%; }
  .history-range { grid-template-columns: 1fr; }
  .history-tasks dl div, .history-differences dl div { grid-template-columns: 1fr; gap: 4px; }
  .history-actions-row button { flex: 1 1 140px; }
}
@media (max-width: 420px) {
  .history-toggle > span { display: block; margin: 8px 0 0; }
  .history-option > label, .history-check, .history-review-gate { gap: 8px; }
  .history-content h4 { margin-top: 24px; }
}
</style>
