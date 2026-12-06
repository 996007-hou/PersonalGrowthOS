<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, ApiError } from '../api'
import type { GrowthRecord, RecordDetail, TaskState } from '../record-api'
import type { MemoryCandidates, MemorySource } from '../memory-api'
import { contextText, kindLabel, misunderstandingText, scopeLabel } from '../memory-api'
import type {
  ContextCandidate, ContextIntentSnapshot, ContextPreview, ContextSelection, ContextVerify,
} from '../memory-context-api'
import {
  CONTEXT_EXPRESSION_MAX, CONTEXT_PAGE_MAX, CONTEXT_SELECTED_MAX,
  contextErrorText, matchReasonText, verifyFailureText,
} from '../memory-context-api'

// R1 §7：面板自管目标/任务、表达、分页、候选、ID意向、歧义人工确认、verify、来源详情与异步代次。
// 只读：不发任何业务写命令；来源核对经 add/clear 上报父层，父层按 record 只认最新 read_id。
const props = defineProps<{
  active: boolean
  revision: number
  writeLocked: boolean
  sourceGuardIds: readonly string[]
  onBack: () => void
  fixedGoalId?: string
  expressionSource?: string
  backLabel?: string
}>()
const emit = defineEmits<{
  busy: [boolean]
  sourceGuardAdd: [{ record_id: string; read_id: string }]
  sourceGuardClear: [{ record_id: string; read_id: string }]
  context: [Record<string, unknown> | null]
  contextPending: [boolean]
  selectionDropped: []
}>()

const view = ref<'candidates' | 'verified' | 'source'>('candidates')
const error = ref(''), notice = ref('')
const pendingReads = ref(new Set<number>())
const busy = computed(() => pendingReads.value.size > 0)
let readSequence = 0, sourceBusy: number | null = null, tasksBusy: number | null = null
function beginRead() { const id = ++readSequence; pendingReads.value.add(id); return id }
function endRead(id: number) { pendingReads.value.delete(id) }
watch(busy, value => emit('busy', value), { immediate: true, flush: 'sync' })
const goalId = ref(props.fixedGoalId ?? ''), taskId = ref('')
const expression = ref(Array.from(props.expressionSource ?? '').length <= 500 ? props.expressionSource ?? '' : '')
const goals = ref<{ id: string; title: string }[]>([])
const tasks = ref<{ id: string; title: string; status: TaskState }[]>([])
const goalsError = ref(''), tasksError = ref('')
const round = ref<ContextPreview | null>(null)
interface RequestIdentity {
  request_id: string; goal_id: string; task_id: string | null
  expression: string; expected_revision: number
}
const roundRequest = ref<RequestIdentity | null>(null)
// ID意向跨失效保留（§136）；当前有效已选是带快照的 Map，新一轮即清空（§142）。
const intents = ref(new Set<string>())
const selected = ref(new Map<string, ContextIntentSnapshot>())
const verifyFailures = ref<{ memory_id: string | null; reason: string }[]>([])
const verified = ref<ContextCandidate[] | null>(null)
const returnView = ref<'candidates' | 'verified'>('candidates')
interface SourceRead {
  recordId: string; readId: string
  item: ContextCandidate; from: 'candidates' | 'verified'
  record: GrowthRecord | null; candidates: MemoryCandidates | null
  detailRevision: number | null; candidatesRevision: number | null
  inconsistent: string; error: string; retryable: boolean
}
const sourceRead = ref<SourceRead | null>(null)
// 递增请求代次：回包核对当前代次与请求身份，晚到/关闭/失活请求一律丢弃（§142）。
let previewGen = 0, verifyGen = 0, sourceGen = 0, goalsGen = 0, tasksGen = 0

async function run(action: () => Promise<void>) {
  if (busy.value) return
  const read = beginRead(); error.value = ''
  try { await action() }
  catch (cause) { if (pendingReads.value.has(read) && props.active) error.value = contextErrorText(cause) }
  finally { endRead(read) }
}

// 轮次失效：清正文/核对包/选择快照并作废进行中代次；人工表达与纯ID意向保留（§136/§139）。
function invalidateRound() {
  round.value = null; roundRequest.value = null; verified.value = null
  selected.value = new Map()
  ++previewGen; ++verifyGen
  if (view.value === 'verified') view.value = 'candidates'
}
function cancelSource(clear = true) {
  ++sourceGen
  if (sourceBusy !== null) endRead(sourceBusy)
  sourceBusy = null
  if (clear) {
    sourceRead.value = null
    if (view.value === 'source') view.value = 'candidates'
  }
}
// 真实输入/材料变化：连同可追踪的核对失败原因一起清（§140 仅在真实变化时）。
function clearTransient(keepSource = false) {
  invalidateRound(); verifyFailures.value = []
  cancelSource(!keepSource)
}
function invalidateEverything() {
  clearTransient(); ++goalsGen; ++tasksGen
  pendingReads.value.clear(); tasksBusy = null
}

watch(() => props.active, active => {
  if (active) {
    invalidateEverything()
    notice.value = '请重新读取候选，确认当前材料后再选择。'
    void run(bootstrapGoals)
  } else {
    invalidateEverything()
  }
}, { immediate: true })
function clearDropNotice() {
  // 失效语义保持原样：无论有没有选择，正文/材料变化都必须作废旧 preview/verify/source 代次。
  const dropped = props.expressionSource !== undefined && selected.value.size > 0
  clearTransient()
  // 事件只在 AI 场景（有 expressionSource）真的丢掉非空选择时上报；F04 独立页不报。
  if (dropped) emit('selectionDropped')
}
watch(() => props.revision, () => clearDropNotice())
watch(() => props.writeLocked, locked => { if (locked) clearTransient() })
watch(expression, () => clearDropNotice())
watch(() => props.fixedGoalId, value => { if (value !== undefined) goalId.value = value })
watch(() => props.expressionSource, value => {
  if (value === undefined) return
  expression.value = Array.from(value).length <= CONTEXT_EXPRESSION_MAX ? value : ''
  // 正文变化：非空选择会在这里被丢掉，必须让父层知道（不是静默少发）。
  clearDropNotice()
})
watch(goalId, () => {
  taskId.value = ''; tasks.value = []; tasksError.value = ''
  clearTransient(); void loadTasks()
})
watch(taskId, () => clearTransient())
// 新增涉及已选来源的守卫，立即使核对包整体不可用并作废进行中的 verify 代次（§130）。
watch(() => props.sourceGuardIds, ids => {
  if (![...selected.value.values()].some(s => s.source_record_id && ids.includes(s.source_record_id))) return
  ++verifyGen; verified.value = null
  if (view.value === 'verified') view.value = 'candidates'
}, { deep: true })
function focusChanged(event: Event) {
  if (!props.active) return
  invalidateEverything()
  notice.value = '窗口焦点已变化，请重新读取候选并核对当前选择。'
  if (event.type === 'focus') void run(bootstrapGoals)
}
onMounted(() => {
  window.addEventListener('blur', focusChanged)
  window.addEventListener('focus', focusChanged)
})
onBeforeUnmount(() => {
  invalidateEverything()
  window.removeEventListener('blur', focusChanged)
  window.removeEventListener('focus', focusChanged)
})

// 表达按 Unicode 码点计数（与后端一致）；emoji 不算两字。
const expressionLength = computed(() => Array.from(expression.value.trim()).length)
const canRead = computed(() =>
  !!goalId.value && expressionLength.value >= 1 && expressionLength.value <= CONTEXT_EXPRESSION_MAX
  && (props.expressionSource === undefined || props.expressionSource.includes(expression.value.trim())))
const selectedGuardBlocked = computed(() =>
  [...selected.value.values()].some(s => s.source_record_id && props.sourceGuardIds.includes(s.source_record_id)))
const duplicateGroup = computed(() => {
  const counts = new Map<string, number>()
  for (const snapshot of selected.value.values()) {
    if (!snapshot.ambiguity_group_id) continue
    counts.set(snapshot.ambiguity_group_id, (counts.get(snapshot.ambiguity_group_id) ?? 0) + 1)
  }
  return [...counts.values()].some(count => count > 1)
})
// 不含 busy：busy 由 run 的单飞控制；否则 run 先置 busy 会让核对永远提前返回（E007）。
const verifyBlocked = computed(() =>
  props.writeLocked || !round.value || !roundRequest.value || selected.value.size === 0
  || selected.value.size > CONTEXT_SELECTED_MAX || duplicateGroup.value || selectedGuardBlocked.value
  || [...selected.value.values()].some(snapshot => snapshot.request_id !== round.value?.request_id
    || snapshot.request_digest !== round.value?.request_digest || snapshot.revision !== round.value?.revision))
const ambiguousSelected = computed(() =>
  [...selected.value.values()].some(snapshot => snapshot.ambiguity_group_id))

// Reuse the complete verified round, including its source guards. An unfinished selection must
// block the caller rather than silently disappearing from a request's material.
const outgoingContext = computed<Record<string, unknown> | null>(() => {
  if (!props.active || busy.value || !verified.value || verifyBlocked.value
    || !round.value || !roundRequest.value || !canRead.value) return null
  return {
    ...roundRequest.value,
    request_digest: round.value.request_digest,
    selections: [...selected.value.values()].map(snapshot => ({
      memory_id: snapshot.memory_id, version: snapshot.version,
      basis_digest: snapshot.basis_digest, ambiguity_digest: snapshot.ambiguity_digest,
    })),
  }
})
watch(outgoingContext, value => emit('context', value), { immediate: true })
watch(() => selected.value.size > 0 && outgoingContext.value === null,
  value => emit('contextPending', value), { immediate: true })

function snapshotOf(item: ContextCandidate): ContextIntentSnapshot {
  const current = round.value!
  return {
    memory_id: item.memory_id, version: item.version, basis_digest: item.basis_digest,
    ambiguity_group_id: item.ambiguity?.group_id ?? null,
    ambiguity_digest: item.ambiguity?.ambiguity_digest ?? null,
    source_record_id: item.source?.record_id ?? null,
    source_fact_id: item.source?.fact_id ?? null,
    source_digest: item.source?.source_digest ?? null,
    request_id: current.request_id, request_digest: current.request_digest, revision: current.revision,
  }
}
function toggle(item: ContextCandidate, event: Event) {
  const checkbox = event.target as HTMLInputElement
  if (props.writeLocked || busy.value || !round.value || !roundRequest.value) {
    checkbox.checked = selected.value.has(item.memory_id); return
  }
  notice.value = ''; error.value = ''
  if (selected.value.has(item.memory_id)) {
    selected.value.delete(item.memory_id)
    intents.value.delete(item.memory_id) // 明确取消：意向一并移除
  } else {
    if (selected.value.size >= CONTEXT_SELECTED_MAX) {
      notice.value = `一次最多核对 ${CONTEXT_SELECTED_MAX} 条，先取消一条再选择。`
      checkbox.checked = false
      return
    }
    if (item.ambiguity && [...selected.value.values()].some(snapshot =>
      snapshot.ambiguity_group_id === item.ambiguity?.group_id)) {
      notice.value = '这个语境已有一条所选修正，请先取消，再择一或不选。'
      checkbox.checked = false; return
    }
    selected.value.set(item.memory_id, snapshotOf(item))
    intents.value.add(item.memory_id)
  }
  checkbox.checked = selected.value.has(item.memory_id)
  ++verifyGen
  verified.value = null
  verifyFailures.value = []
}
function isChecked(item: ContextCandidate) { return selected.value.has(item.memory_id) }
function isIntentOnly(item: ContextCandidate) {
  return intents.value.has(item.memory_id) && !selected.value.has(item.memory_id)
}
const shortId = (id: string) => id.slice(0, 8)

async function bootstrapGoals() {
  const gen = ++goalsGen
  goalsError.value = ''
  try {
    const data = await api<{ items: { id: string; title: string; status: string }[] }>('/api/goals')
    if (gen !== goalsGen || !props.active) return // 晚到/失活丢弃
    applyGoals(data.items)
    if (goalId.value) await loadTasks()
  } catch (cause) {
    if (gen !== goalsGen || !props.active) return
    goalsError.value = contextErrorText(cause, '目标列表读取失败，请重试。')
  }
}

async function loadTasks() {
  const id = goalId.value
  const gen = ++tasksGen
  if (tasksBusy !== null) endRead(tasksBusy)
  tasksBusy = null
  if (!id) { tasks.value = []; return }
  const read = beginRead(); tasksBusy = read
  tasksError.value = ''
  try {
    const data = await api<{ tasks: { id: string; title: string; status: TaskState }[] }>(
      `/api/goals/${id}/plan`)
    if (gen !== tasksGen || goalId.value !== id || !props.active) return
    tasks.value = data.tasks.filter(task => task.status !== 'dropped') // dropped 不能作为当前事项
    if (taskId.value && !tasks.value.some(task => task.id === taskId.value)) taskId.value = ''
  } catch (cause) {
    if (gen !== tasksGen || goalId.value !== id || !props.active) return
    tasksError.value = contextErrorText(cause, '任务列表读取失败；可重试，或先不选任务。')
  } finally {
    endRead(read)
    if (tasksBusy === read) tasksBusy = null
  }
}

function applyGoals(items: { id: string; title: string; status: string }[]) {
  goals.value = items.filter(goal => goal.status === 'active')
    .map(goal => ({ id: goal.id, title: goal.title }))
  if (goalId.value && !goals.value.some(goal => goal.id === goalId.value)) goalId.value = ''
}

function sameInput(request: RequestIdentity) {
  return props.active && !props.writeLocked && goalId.value === request.goal_id
    && (taskId.value || null) === request.task_id && expression.value.trim() === request.expression
}
function matchesPage(data: ContextPreview, request: RequestIdentity, offset: number, digest?: string) {
  return Array.isArray(data?.items) && data.request_id === request.request_id && /^[a-f0-9]{64}$/.test(data.request_digest)
    && (!digest || data.request_digest === digest) && data.revision === request.expected_revision
    && data.scope?.goal_id === request.goal_id && data.scope?.task_id === request.task_id
    && data.offset === offset && data.limit === CONTEXT_PAGE_MAX && data.items.length <= CONTEXT_PAGE_MAX
}

async function readRound() {
  const expressionText = expression.value.trim()
  if (!canRead.value || props.writeLocked) return
  const selectedGoal = goalId.value, selectedTask = taskId.value || null
  invalidateRound(); cancelSource() // 新轮保留纯ID意向和上次失败原因，可用选择必须手动重核。
  const requestId = crypto.randomUUID()
  const gen = ++previewGen
  const propsRevisionAtSend = props.revision
  let expectedRevision: number
  try {
    // 用户主动新读取：从真实 GET /api/goals 取当前 revision，不信任可能落后的全局提示值（§9）。
    const listing = await api<{ items: { id: string; title: string; status: string }[]; revision: number }>(
      '/api/goals')
    if (gen !== previewGen || !props.active) return
    expectedRevision = listing.revision
    applyGoals(listing.items); goalsError.value = ''
    if (goalId.value !== selectedGoal) {
      notice.value = '当前目标已变化，请重新选择进行中的目标。'; return
    }
  } catch (cause) {
    if (gen !== previewGen) return
    error.value = contextErrorText(cause, '读取未完成，请重试。')
    invalidateRound() // 读取失败：清旧正文与可用包，保留表达与ID意向，不冒充零候选
    return
  }
  try {
    const request: RequestIdentity = {
      request_id: requestId, goal_id: selectedGoal, task_id: selectedTask,
      expression: expressionText, expected_revision: expectedRevision,
    }
    if (!sameInput(request)) return
    const data = await api<ContextPreview>('/api/memory-context/preview', {
      ...request, offset: 0, limit: CONTEXT_PAGE_MAX,
    }, crypto.randomUUID())
    if (gen !== previewGen || !sameInput(request)) return // 晚到丢弃，不覆盖新状态
    if (props.revision !== propsRevisionAtSend) { // 请求途中材料已变化：严格拒绝
      clearTransient(); notice.value = '材料刚变化，请重新读取。'; return
    }
    if (!matchesPage(data, request, 0)) {
      error.value = '候选响应与请求身份不符，请重新读取。'
      invalidateRound(); return
    }
    roundRequest.value = request; round.value = data; view.value = 'candidates'; notice.value = ''
  } catch (cause) {
    if (gen !== previewGen) return
    error.value = contextErrorText(cause)
    invalidateRound()
  }
}

async function readPage(offset: number) {
  const current = round.value
  const request = roundRequest.value
  if (!current || !request || !sameInput(request)) return
  if (offset < 0 || offset >= Math.max(current.eligible_total, 1)) return
  const gen = ++previewGen
  const propsRevisionAtSend = props.revision
  verified.value = null
  try {
    const data = await api<ContextPreview>('/api/memory-context/preview', {
    // 同轮翻页：沿用同一 request_id/表达/revision 与其摘要（§138）
    ...request,
    offset, limit: current.limit,
  }, crypto.randomUUID())
    if (gen !== previewGen || !sameInput(request) || roundRequest.value !== request) return
    if (props.revision !== propsRevisionAtSend) { clearTransient(); notice.value = '材料刚变化，请重新读取。'; return }
    if (!matchesPage(data, request, offset, current.request_digest)) {
      error.value = '候选响应与本轮身份不符，请重新读取。'
      invalidateRound(); return
    }
    round.value = data
  } catch (cause) {
    if (gen !== previewGen) return
    error.value = contextErrorText(cause)
    invalidateRound()
  }
}
function readNextPage() {
  const current = round.value
  if (current && current.next_offset !== null) void run(() => readPage(current.next_offset!))
}
function readPrevPage() {
  const current = round.value
  if (current) void run(() => readPage(Math.max(0, current.offset - current.limit)))
}

async function verifySelections() {
  const current = round.value
  const request = roundRequest.value
  if (!current || !request || !sameInput(request) || verifyBlocked.value) return
  const gen = ++verifyGen
  const parentRevision = props.revision
  verified.value = null
  const selections: ContextSelection[] = [...selected.value.values()].map(snapshot => ({
    memory_id: snapshot.memory_id, version: snapshot.version,
    basis_digest: snapshot.basis_digest, ambiguity_digest: snapshot.ambiguity_digest,
  }))
  try {
    const data = await api<ContextVerify>('/api/memory-context/verify', {
      ...request,
      request_digest: current.request_digest, selections,
    }, crypto.randomUUID())
    // 接受回包前重查代次与已选来源守卫；期间建立的限制不能被早先回包覆盖（§130）。
    if (gen !== verifyGen || !sameInput(request) || roundRequest.value !== request) return
    if (selectedGuardBlocked.value) return
    if (props.revision !== parentRevision || data.request_id !== request.request_id
      || data.request_digest !== current.request_digest || (data.ok && data.revision !== current.revision)) {
      clearTransient(); notice.value = '核对响应与本轮身份不符，请重新读取并核对。'; return
    }
    if (!data.ok) {
      // selected 整体为空、旧页正文清除；输入/ID意向/ID及原因保留（§140）
      clearTransient()
      verifyFailures.value = data.failures
        .map(entry => ({ memory_id: entry.memory_id, reason: verifyFailureText(entry.reason_code) }))
      notice.value = '核对未全部通过：请重新读取候选，再人工核对当前条目。'
      return
    }
    if (!Array.isArray(data.selected) || data.selected.length !== selections.length || data.selected.length > CONTEXT_SELECTED_MAX
      || new Set(data.selected.map(item => item.memory_id)).size !== data.selected.length
      || data.selected.some(item => !selections.some(expected => expected.memory_id === item.memory_id
        && expected.version === item.version && expected.basis_digest === item.basis_digest
        && expected.ambiguity_digest === (item.ambiguity?.ambiguity_digest ?? null)))) {
      clearTransient(); error.value = '核对结果与本次所选不符，请重新读取。'; return
    }
    verifyFailures.value = []
    verified.value = data.selected; view.value = 'verified'
  } catch (cause) {
    if (gen !== verifyGen) return
    error.value = contextErrorText(cause)
    clearTransient() // 核对失败同样清旧正文与可用包
  }
}

async function openSource(item: ContextCandidate, from: 'candidates' | 'verified' = 'candidates') {
  const source: MemorySource | null = item.source
  const request = roundRequest.value, currentRound = round.value
  if (!source || !request || !currentRound || !sameInput(request) || props.writeLocked || busy.value) return
  const recordId = source.record_id
  const readId = crypto.randomUUID()
  const gen = ++sourceGen
  const read = beginRead(); sourceBusy = read
  const parentRevision = props.revision
  // 所点行的不可变期望身份：record/fact/source_digest（null 也严格）+ 打开时的候选轮次（§132）。
  const expected = {
    record_id: recordId, fact_id: source.fact_id ?? null,
    source_digest: source.source_digest ?? null,
    round_request_id: currentRound.request_id,
    revision: currentRound.revision,
  }
  returnView.value = from
  emit('sourceGuardAdd', { record_id: recordId, read_id: readId }) // add 永远在第一 GET 之前
  sourceRead.value = {
    recordId, readId, item, from, record: null, candidates: null,
    detailRevision: null, candidatesRevision: null, inconsistent: '', error: '', retryable: false,
  }
  view.value = 'source'
  const isCurrent = () => gen === sourceGen && props.active && !props.writeLocked
    && props.revision === parentRevision && view.value === 'source'
    && sourceRead.value?.readId === readId && roundRequest.value === request && sameInput(request)
  const drop = (message: string, retryable: boolean) => {
    if (!isCurrent()) return // 晚到失败丢弃；守卫保留，不覆盖新状态
    sourceRead.value = { ...sourceRead.value!, error: message, retryable }
  }
  try {
    const detail = await api<RecordDetail>(`/api/records/${recordId}`)
    if (!isCurrent()) return
    if (detail.record.id !== recordId) {
      clearTransient(true)
      sourceRead.value = { ...sourceRead.value!, inconsistent: '来源响应与所点记录不一致，请重新读取候选。' }
      return
    }
    sourceRead.value = { ...sourceRead.value!, record: detail.record, detailRevision: detail.revision }
    const data = await api<MemoryCandidates>(`/api/records/${recordId}/memory-candidates`)
    if (!isCurrent()) return
    const fact = detail.record.confirmed_fact
    const candidateFactId = data.source?.fact_id ?? null
    const mismatch: string[] = []
    if ((data.source?.record_id ?? null) !== expected.record_id) mismatch.push('来源记录')
    if (candidateFactId !== (fact?.id ?? null)) mismatch.push('确认事实')
    if (candidateFactId !== expected.fact_id) mismatch.push('所点行期望的来源事实')
    if ((data.source?.source_digest ?? null) !== expected.source_digest) mismatch.push('来源内容摘要')
    if (detail.revision !== data.revision || data.revision !== expected.revision) mismatch.push('本轮资料')
    if (!data.source?.valid) mismatch.push('来源有效性')
    if (expected.round_request_id && round.value?.request_id !== expected.round_request_id) {
      mismatch.push('候选轮次')
    }
    if (mismatch.length) {
      // 材料变化先失效整轮（正文/核对包），守卫保留；传输失败与材料变化分开表达（§132）。
      clearTransient(true)
      sourceRead.value = {
        ...sourceRead.value!, candidates: data, candidatesRevision: data.revision,
        inconsistent:
          `来源材料与所点行期望不一致（${mismatch.join('、')}）；该来源保持核对限制，请重新读取候选。`,
      }
      return
    }
    sourceRead.value = { ...sourceRead.value!, candidates: data, candidatesRevision: data.revision }
    if (isCurrent()) emit('sourceGuardClear', { record_id: recordId, read_id: readId })
  } catch (cause) {
    if (isCurrent() && cause instanceof ApiError && cause.code === 'NOT_FOUND') {
      clearTransient(true)
      sourceRead.value = { ...sourceRead.value!, inconsistent: '来源未能与当前资料核对，请返回并重新读取候选。' }
    } else {
      drop(contextErrorText(cause, '来源暂时未读回，请重试；关闭本提示不会解除核对限制。'), true)
    }
  } finally {
    endRead(read)
    if (sourceBusy === read) sourceBusy = null
  }
}
function retrySource() {
  const current = sourceRead.value
  if (current?.retryable) void openSource(current.item, current.from)
}
function leaveSource() {
  cancelSource() // 关闭只释放本次忙碌状态，保留父层守卫；旧finally不能释放后一次读取。
  view.value = returnView.value === 'verified' && verified.value ? 'verified' : 'candidates'
}

const pageLabel = computed(() => {
  const current = round.value
  if (!current) return ''
  const page = Math.floor(current.offset / CONTEXT_PAGE_MAX) + 1
  return `第 ${page} 页 · 共 ${current.eligible_total} 条资格通过`
})
</script>

<template>
  <section class="context-panel" :aria-busy="busy">
    <div class="context-heading">
      <div>
        <h3>为当前事项选记忆</h3>
      </div>
      <button type="button" :disabled="busy || props.writeLocked" @click="props.onBack()">{{ props.backLabel ?? '返回个人记忆' }}</button>
    </div>
    <p class="context-muted">选择目标并写下当前表达，再读取候选。哪些适合这件事，由你判断。</p>

    <div class="context-form">
      <label>
        目标
        <select v-model="goalId" :disabled="props.writeLocked || busy || props.fixedGoalId !== undefined">
          <option value="" disabled>选择一个进行中的目标</option>
          <option v-for="goal in goals" :key="goal.id" :value="goal.id">{{ goal.title }}</option>
        </select>
      </label>
      <p v-if="goalsError" class="context-warning" role="alert">
        {{ goalsError }}
        <button type="button" class="text-button" :disabled="busy" @click="run(bootstrapGoals)">重试</button>
      </p>
      <label>
        当前事项（可选；已完成事项也可复盘）
        <select v-model="taskId" :disabled="props.writeLocked || busy || !goalId">
          <option value="">整个目标</option>
          <option v-for="task in tasks" :key="task.id" :value="task.id">
            {{ task.title }}（{{ task.status === 'done' ? '已完成' : '进行中' }}）
          </option>
        </select>
      </label>
      <p v-if="tasksError" class="context-warning" role="alert">
        {{ tasksError }}
        <button type="button" class="text-button" :disabled="busy" @click="run(loadTasks)">重试</button>
      </p>
      <label>
        现在的表达（你在做什么、在想什么）
        <input
          v-model="expression" :disabled="props.writeLocked || busy"
          placeholder="例如：规划建模练习时"
        >
        <small v-if="expressionLength" class="context-muted">
          {{ expressionLength }}/{{ CONTEXT_EXPRESSION_MAX }} 字
        </small>
        <small v-if="props.expressionSource !== undefined" class="context-muted">关联表达须来自本次正文，最多 500 字；正文变化后需要重新选择与核对。</small>
      </label>
      <button
        type="button" :class="round ? 'text-button' : 'primary'" :disabled="!canRead || props.writeLocked || busy"
        @click="run(readRound)"
      >
        读取候选
      </button>
    </div>

    <p v-if="error" class="context-warning" role="alert">{{ error }}</p>
    <p v-else-if="notice" class="context-muted" role="status">{{ notice }}</p>

    <ul v-if="verifyFailures.length" class="context-failures">
      <li v-for="(failure, index) in verifyFailures" :key="failure.memory_id ?? `request-${index}`">
        <strong>上次核对未通过</strong><template v-if="failure.memory_id">（所选 {{ shortId(failure.memory_id) }}）</template>：{{ failure.reason }}
      </li>
    </ul>

    <template v-if="view === 'candidates' && round">
      <p class="context-muted">
        {{ round.scope.goal_title }}
        <template v-if="round.scope.task_title"> · {{ round.scope.task_title }}</template>
        · {{ pageLabel }}
      </p>
      <p v-if="round.items.length === 0" class="context-muted">
        {{ round.eligible_total === 0
          ? '当前表达下没有资格通过的候选；可以调整表达或稍后再读。'
          : '这一页没有条目，可用「上一页」复查。' }}
      </p>
      <ul v-else class="context-list">
        <li v-for="item in round.items" :key="item.memory_id">
          <label class="context-row">
            <input
              type="checkbox" :checked="isChecked(item)" :disabled="props.writeLocked || busy"
              @change="toggle(item, $event)"
            >
            <span>
              <strong>{{ item.content }}</strong>
              <small>
                {{ kindLabel(item.kind) }} · {{ scopeLabel(item.scope) }} ·
                {{ matchReasonText(item.match_reason.code) }}
                <template v-if="item.ambiguity">
                  · 歧义：{{ item.ambiguity.member_count }} 条同语境、
                  {{ item.ambiguity.distinct_correction_count }} 种不同修正，请核对后择一或不选
                </template>
              </small>
              <small v-if="item.context">触发语境：{{ contextText(item.context) }}</small>
              <small v-if="item.kind === 'contextual_correction'">
                原误解：{{ misunderstandingText(item.original_misunderstanding) }}
              </small>
              <small v-if="item.source">来源目标：{{ item.source.goal_title ?? '无' }}</small>
              <small v-if="isIntentOnly(item)" class="context-stale">上次想选，待重新核对</small>
            </span>
          </label>
          <button
            v-if="item.source" type="button" class="text-button"
            :disabled="props.writeLocked || busy" @click="openSource(item, 'candidates')"
          >
            看来源
          </button>
        </li>
      </ul>
      <div class="context-actions">
        <button
          type="button" :disabled="!round || round.offset === 0 || props.writeLocked || busy"
          @click="readPrevPage"
        >
          上一页
        </button>
        <span class="context-muted">已选 {{ selected.size }}/{{ CONTEXT_SELECTED_MAX }}</span>
        <button
          type="button" class="primary" :disabled="verifyBlocked || busy"
          @click="run(verifySelections)"
        >
          核对本次所选
        </button>
        <button
          type="button" class="text-button"
          :disabled="!round || round.next_offset === null || props.writeLocked || busy"
          @click="readNextPage"
        >
          下一页
        </button>
      </div>
      <p v-if="duplicateGroup" class="context-warning">同一歧义组只能选择一条，请调整后再核对。</p>
      <p v-else-if="selectedGuardBlocked" class="context-warning">
        所选来源尚未成功核对；请打开对应来源重读，再核对本次所选。
      </p>
      <p v-else-if="ambiguousSelected" class="context-muted">
        所选包含歧义组：同一组最多选择一条，请核对当前修正后择一或不选。
      </p>
    </template>

    <template v-else-if="view === 'verified' && verified">
      <h4>本次核对通过的内容</h4>
      <ul class="context-list">
        <li v-for="item in verified" :key="item.memory_id">
          <strong>{{ item.content }}</strong>
          <small>{{ kindLabel(item.kind) }} · {{ scopeLabel(item.scope) }}</small>
          <small v-if="item.context">触发语境：{{ contextText(item.context) }}</small>
          <small v-if="item.kind === 'contextual_correction'">
            原误解：{{ misunderstandingText(item.original_misunderstanding) }}
          </small>
          <small v-if="item.source">来源目标：{{ item.source.goal_title ?? '无' }}</small>
          <button
            v-if="item.source" type="button" class="text-button"
            :disabled="props.writeLocked || busy" @click="openSource(item, 'verified')"
          >
            看来源
          </button>
        </li>
      </ul>
      <div class="context-actions">
        <button type="button" :disabled="props.writeLocked || busy" @click="view = 'candidates'; verified = null">
          返回候选
        </button>
      </div>
      <p class="context-muted">材料或所选一旦变化，这份核对结果整体作废，需要重新读取与核对。</p>
    </template>

    <template v-else-if="view === 'source' && sourceRead">
      <h4>来源原文</h4>
      <template v-if="sourceRead.record">
        <dl class="context-source">
          <dt>原始记录</dt>
          <dd>{{ sourceRead.record.raw_text }}</dd>
          <dt>确认事实</dt>
          <dd>{{ sourceRead.record.confirmed_fact?.statement ?? '（这条记录还没有确认事实）' }}</dd>
          <template v-if="sourceRead.candidates">
            <dt>来源记忆</dt>
            <dd>
              {{
                sourceRead.candidates.existing_memory_id ? '这条来源已有记忆' : '这条来源还没有记忆'
              }}
              {{
                sourceRead.candidates.blocked_reason
                  ? `；当前不能从这里整理：${sourceRead.candidates.blocked_reason}` : ''
              }}
            </dd>
            <dt v-if="!sourceRead.inconsistent">核对结果</dt>
            <dd v-if="!sourceRead.inconsistent">已读回同一来源及当前确认事实。</dd>
          </template>
        </dl>
      </template>
        <p v-if="sourceRead.error" class="context-warning" role="alert">
          {{ sourceRead.error }}
          <button
            v-if="sourceRead.retryable" type="button" class="text-button"
            :disabled="props.writeLocked || busy" @click="retrySource"
          >
            重试
          </button>
        </p>
        <p v-else-if="sourceRead.inconsistent" class="context-warning" role="alert">{{ sourceRead.inconsistent }}</p>
      <p v-else-if="!sourceRead.record" class="context-muted">正在读取来源…</p>
      <div class="context-actions">
        <button type="button" :disabled="props.writeLocked" @click="leaveSource">返回</button>
      </div>
    </template>

    <p v-else class="context-muted">
      选择目标并写下当前表达后，点「读取候选」；没有读取成功前这里不显示任何候选。
    </p>
  </section>
</template>

<style scoped>
.context-panel { border-top: 1px solid var(--line); margin-top: 32px; padding-top: 20px; max-width: 72ch; overflow-wrap: anywhere; }
.context-heading { display: flex; gap: 16px; align-items: flex-start; justify-content: space-between; }
.context-heading > div { min-width: 0; }
.context-heading > button { flex-shrink: 0; white-space: nowrap; }
.context-heading h3 { font-size: 18px; margin: 0 0 8px; }
.context-panel h4 { font-size: 15px; margin: 24px 0 10px; }
.context-muted { color: var(--muted); line-height: 1.6; }
.context-warning { color: #775218; background: #fff6e8; border-radius: 8px; padding: 12px 16px; line-height: 1.6; }
.context-form { display: grid; gap: 14px; margin: 16px 0; }
.context-form label { display: grid; gap: 6px; margin: 0; }
.context-form select,
.context-form input { font: inherit; color: var(--ink); background: var(--surface); width: 100%; min-height: 44px; padding: 8px 12px; border: 1px solid var(--line); border-radius: 6px; }
.context-form > button { justify-self: start; }
.context-failures { list-style: none; margin: 16px 0; padding: 12px 16px; background: #fff6e8; border-radius: 8px; display: grid; gap: 6px; }
.context-list { list-style: none; margin: 16px 0; padding: 0; }
.context-list li { border-bottom: 1px solid var(--line); padding: 14px 0; display: grid; gap: 6px; }
.context-row { display: flex; flex-direction: row; gap: 10px; align-items: flex-start; margin: 0; cursor: pointer; }
.context-row input { width: auto; margin-top: 3px; }
.context-row span { display: grid; gap: 4px; min-width: 0; }
.context-row strong { font-size: 15px; }
.context-row small { color: var(--muted); line-height: 1.5; }
.context-row .context-stale { color: #775218; }
.context-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin: 16px 0; }
.context-source { margin: 16px 0; }
.context-source > div { display: grid; grid-template-columns: 96px 1fr; gap: 12px; padding: 10px 0; border-bottom: 1px solid var(--line); }
.context-source dt { color: var(--muted); }
.context-source dd { margin: 0; white-space: pre-wrap; }
</style>
