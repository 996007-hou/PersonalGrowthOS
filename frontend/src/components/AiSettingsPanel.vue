<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import type { GoalSummary } from '../api'
import type { AiEntry, AiJobStatus, AiPreparation, AiPurpose, AiSettings, BudgetPlanCommand, BudgetSnapshot, CredentialStatus, LiveStage, SendCommand } from '../ai-api'
import {
  CURRENCY_SYMBOLS, MISSING_LABELS, PURPOSES, aiErrorText, aiJobStatus, aiSettings,
  cancelJob, createPreparation, formatMicros, isDefinitiveAiError, liveStage, liveStageSender,
  microsFromInput, microsToInput, sendJob,
} from '../ai-api'
import AiMaterialReview from './AiMaterialReview.vue'
import AiCredentialForm from './AiCredentialForm.vue'
import MemoryContextPanel from './MemoryContextPanel.vue'
import AiSuggestionPanel from './AiSuggestionPanel.vue'

// AI 设置面板（R1 §7）：服务状态按 settings.mode 实际显示（live / test_fixture / 未配置）；
// 预算计划 / 用量 / 核对草稿。保存 Key、保存预算、准备、查询、重启都不发送任何请求；
// 只有在核对区明确同意这一次才走 transport。
// 核对区只做本机草稿（手输正文 + 主动目标摘要），不是已保存记录。
// 交互保护：
// - 保存/发送网络未知时固定原 key/body，只能重试这次发送或查询当前读数；
//   没有"放弃"入口可换 key 绕过原命令；GET 读数不冒充本次保存回执。
// - focus/revision/active 与内容（正文/选择/预算版本/目标源）变化均作废
//   在途与已有普通草稿并丢弃旧响应；未知命令保留，可凭 jobId+digest 回收。
// - 未保存编辑（dirty）纳入 draft emit，触发根导航/原生关闭保护；
//   提供明确的"放弃未保存编辑"，只清本地输入，不清未知写命令。
interface SaveCommand { key: string; body: BudgetPlanCommand }
interface SendAttempt { jobId: string; key: string; body: SendCommand }
interface BudgetBaseline { currency: '' | 'CNY' | 'USD'; cycle: string; perCall: string }

const props = defineProps<{
  entry?: AiEntry | null
  active: boolean
  revision: number
  goals: GoalSummary[]
}>()
const emit = defineEmits<{
  busy: [boolean]
  draft: [boolean]
  preview: [boolean]
  back: []
  adopt: [Record<string, unknown>]
}>()

const settings = ref<AiSettings | null>(null)
const configurationOpen = ref(false)
const showConfiguration = computed(() => !props.entry || configurationOpen.value)
// H05：额度阶段与"单次约束"读数；切换只调整额度，不发送任何请求。
const stage = ref<LiveStage | null>(null)
const stageError = ref('')
const switchStage = liveStageSender()
// 记忆上下文：只从当前明确选中的单个目标读取；切换目标或正文即清空。
const memoryContext = ref<Record<string, unknown> | null>(null)
const memoryPending = ref(false)
// 「选择已被清空、尚待用户决定」：不被随后的 contextPending=false / context=null 自动解除。
const selectionStale = ref(false)
const memoryOpen = ref(true)
function applyMemoryContext(value: Record<string, unknown> | null) {
  memoryContext.value = value
  // 新的有效完整核对输出 => 用户已经重新选择并核对，解除"待决定"。
  if (value) selectionStale.value = false
  invalidateDraft()
}
function invalidateOrdinaryDraft() {
  // 发送中/忙碌时不动，避免把正在进行的发送上下文清掉；未知写命令由 invalidateDraft 自己保留。
  if (busy.value || locked.value) return
  invalidateDraft()
}

function onSelectionDropped() {
  selectionStale.value = true
  invalidateOrdinaryDraft()
}

function onContextPending(value: boolean) {
  const turnedPending = value && !memoryPending.value
  memoryPending.value = value
  // 未完成的记忆选择让旧的普通准备包不再代表这次请求：作废它，避免还能点旧包的"同意并发送"。
  if (turnedPending) invalidateOrdinaryDraft()
}
function omitMemories() {
  memoryOpen.value = false
  memoryContext.value = null
  memoryPending.value = false
  // 用户明确"本次不使用记忆"是唯一的手动解除方式。
  selectionStale.value = false
  invalidateDraft()
}
// 来源核对 guard：按 record 只认最新 read_id；未清之前避免发送/采用，也不静默丢用户的选择。
const guards = ref<Record<string, string>>({})
const guardIds = computed(() => Object.keys(guards.value))
function onGuardAdd(payload: { record_id: string; read_id: string }) {
  guards.value = { ...guards.value, [payload.record_id]: payload.read_id }
}
function onGuardClear(payload: { record_id: string; read_id: string }) {
  if (guards.value[payload.record_id] !== payload.read_id) return
  const next = { ...guards.value }
  delete next[payload.record_id]
  guards.value = next
}
function useSyntheticTest() {
  purpose.value = 'goal_plan'
  selectedGoalIds.value = []
  inputText.value = '用合成资料做一次连通测试：请给出一个最小计划，不包含任何个人信息。'
  memoryContext.value = null
  notice.value = '已填入固定合成输入；仍需经过同一核对、预算与代次检查，单次最多 0.10 元。'
}
// H02: 凭据状态变化只更新本地读数；保存成功不代表在线调用已连通。
function applyCredentialStatus(status: CredentialStatus) {
  if (!settings.value) return
  settings.value = {
    ...settings.value,
    has_credential: status.has_credential,
    credential_generation: status.credential_generation,
    credential_supported: status.supported,
  }
}
const error = ref('')
const notice = ref('')
const pending = ref(new Set<symbol>())
const loadGen = ref(0)

const currency = ref<'' | 'CNY' | 'USD'>('')
const cycleInput = ref(''), perCallInput = ref('')
const saveUnknown = ref<SaveCommand | null>(null)
const baseline = ref<BudgetBaseline | null>(null)

const purpose = ref<AiPurpose>('goal_plan')
const inputText = ref('')
// An entry opened from a record or the recovery panel fixes the purpose for this draft.
watch(
  () => props.entry,
  entry => {
    if (!entry) return
    purpose.value = entry.purpose
    if (entry.input_text) inputText.value = entry.input_text
  },
  { immediate: true },
)
const selectedGoalIds = ref<string[]>([])
watch(() => props.entry, () => { selectedGoalIds.value = []; configurationOpen.value = false })
watch([purpose, () => props.entry, () => selectedGoalIds.value.join(',')], () => {
  memoryContext.value = null
  memoryPending.value = false
  selectionStale.value = false
  memoryOpen.value = true
})
const preparation = ref<AiPreparation | null>(null)
const job = ref<AiJobStatus | null>(null)
const prepGen = ref(0)
const sendUnknown = ref<SendAttempt | null>(null)
const now = ref(Date.now())
let ticker: number | undefined

// H02: 凭据表单自己也在写本机存储，父组件的 busy 必须把它算进去。
const credentialWorking = ref(false)
const busy = computed(() => pending.value.size > 0 || credentialWorking.value)

function onCredentialWorking(next: boolean) {
  credentialWorking.value = next
  emit('busy', busy.value)
}

function announceBusy() {
  emit('busy', pending.value.size > 0 || credentialWorking.value)
}
const expired = computed(() =>
  preparation.value !== null && Date.parse(preparation.value.expires_at) <= now.value,
)
const locked = computed(() => saveUnknown.value !== null || sendUnknown.value !== null)
const subviewLocked = computed(() => busy.value || locked.value || memoryPending.value || guardIds.value.length > 0)
function toggleConfiguration() {
  if (subviewLocked.value) return
  configurationOpen.value = !configurationOpen.value
}
const budgetDirty = computed(() => {
  if (baseline.value === null) {
    return currency.value !== '' || cycleInput.value !== '' || perCallInput.value !== ''
  }
  return (
    currency.value !== baseline.value.currency
    || cycleInput.value !== baseline.value.cycle
    || perCallInput.value !== baseline.value.perCall
  )
})
const dirty = computed(() => inputText.value !== '' || selectedGoalIds.value.length > 0 || budgetDirty.value)

function latestRevision() {
  return Math.max(props.revision, settings.value?.revision ?? 0)
}

async function run<T>(work: (symbol: symbol) => Promise<T>): Promise<T | undefined> {
  const symbol = Symbol('ai')
  pending.value.add(symbol)
  announceBusy()
  try {
    return await work(symbol)
  } finally {
    pending.value.delete(symbol)
    // 只有本面板与凭据表单都空闲时才上报 false，避免 finally 误解锁。
    announceBusy()
  }
}

// --- 设置加载与输入基线 -------------------------------------------------------

function applyBudgetToInputs(budget: BudgetSnapshot) {
  currency.value = budget.currency ?? ''
  cycleInput.value = budget.cycle_limit_micros === null ? '' : microsToInput(budget.cycle_limit_micros)
  perCallInput.value = budget.per_call_limit_micros === null ? '' : microsToInput(budget.per_call_limit_micros)
  baseline.value = { currency: currency.value, cycle: cycleInput.value, perCall: perCallInput.value }
}

async function loadStage() {
  try {
    stage.value = await liveStage()
    stageError.value = ''
  } catch (cause) {
    stageError.value = isDefinitiveAiError(cause)
      ? aiErrorText(cause)
      : '额度阶段暂时无法读取，请稍后刷新；这不影响本机其它功能。'
  }
}

async function loadSettings() {
  const gen = ++loadGen.value
  await run(async () => {
    try {
      const data = await aiSettings()
      if (gen !== loadGen.value || !props.active) return
      await loadStage()
      const previous = settings.value
      settings.value = data
      if (!saveUnknown.value && (!baseline.value || !budgetDirty.value)) {
        // First load or untouched inputs: follow the server plan so an
        // existing budget is never wiped by a careless save.
        applyBudgetToInputs(data.budget)
      } else if (
        previous !== null && baseline.value !== null && budgetDirty.value
        && data.budget.settings_version !== previous.budget.settings_version
      ) {
        // Local edits exist and the plan changed elsewhere: keep the edits,
        // invalidate ordinary drafts, and say so.
        invalidateDraft()
        notice.value = '预算计划已在别处更新；你本地的修改尚未保存，请核对后再保存。'
      }
      error.value = ''
    } catch (cause) {
      if (gen !== loadGen.value || !props.active) return
      error.value = aiErrorText(cause)
    }
  })
}

// --- 预算计划 ---------------------------------------------------------------

const cycleMicros = computed(() => microsFromInput(cycleInput.value))
const perCallMicros = computed(() => microsFromInput(perCallInput.value))
const amountsValid = computed(() =>
  cycleMicros.value !== null && perCallMicros.value !== null
  && perCallMicros.value <= cycleMicros.value,
)
const limitExceeded = computed(() =>
  cycleMicros.value !== null && perCallMicros.value !== null
  && perCallMicros.value > cycleMicros.value,
)
const savePossible = computed(() =>
  (currency.value === '' && cycleInput.value.trim() === '' && perCallInput.value.trim() === '')
  || (currency.value !== '' && amountsValid.value),
)

function buildBudgetBody(): BudgetPlanCommand {
  if (currency.value === '') {
    return {
      expected_settings_version: settings.value?.budget.settings_version ?? 0,
      currency: null, cycle_limit_micros: null, per_call_limit_micros: null,
    }
  }
  return {
    expected_settings_version: settings.value?.budget.settings_version ?? 0,
    currency: currency.value,
    cycle_limit_micros: cycleMicros.value,
    per_call_limit_micros: perCallMicros.value,
  }
}

async function saveBudget() {
  if (!savePossible.value || busy.value || locked.value) return
  const command: SaveCommand = { key: crypto.randomUUID(), body: buildBudgetBody() }
  saveUnknown.value = command
  await runSave(command)
}

async function runSave(command: SaveCommand) {
  await run(async () => {
    try {
      const data = await api<AiSettings>('/api/ai/settings', command.body, command.key)
      settings.value = data
      saveUnknown.value = null
      applyBudgetToInputs(data.budget) // baseline updates only on a confirmed save
      error.value = ''
      notice.value = '预算计划已保存。这只是待匹配服务的计划，不代表已产生真实费用。'
    } catch (cause) {
      if (isDefinitiveAiError(cause)) {
        saveUnknown.value = null
        error.value = aiErrorText(cause)
      } else {
        error.value = '保存结果未知：请重试这次保存，或查看当前用量核对。'
      }
    }
  })
}

async function switchToMonthly() {
  if (!stage.value || stage.value.stage !== 'trial' || !settings.value) return
  if (locked.value || busy.value) return
  const ok = window.confirm(
    '切换到月度额度：每月 20 元、单次 0.10 元。试用期已产生的费用仍计入本月，切换不会发送任何请求。继续？',
  )
  if (!ok) return
  await run(async () => {
    try {
      const next = await switchStage({
        expected_settings_version: settings.value!.budget.settings_version,
        expected_policy_version: stage.value!.policy_version,
        acknowledge: true,
      })
      stage.value = next
      notice.value = '已切换到月度额度（每月 20 元、单次 0.10 元）；在线调用仍需在本机配置 Key 后才会启用。'
      error.value = ''
    } catch (cause) {
      error.value = isDefinitiveAiError(cause)
        ? aiErrorText(cause)
        : '切换结果未确认，请以额度读数刷新后的状态为准。'
    }
  })
}

async function refreshUsage() {
  await run(async () => {
    try {
      const data = await aiSettings()
      settings.value = data
      await loadStage()
      notice.value = '以下为当前本机账本读数；它不是上一次保存的回执，不能单独证明已生效。'
      error.value = ''
    } catch (cause) {
      error.value = aiErrorText(cause)
    }
  })
}

function abandonEdits() {
  // Local-only reset; unknown save/send commands are never touched here.
  inputText.value = ''
  selectedGoalIds.value = []
  if (baseline.value === null) {
    currency.value = ''
    cycleInput.value = ''
    perCallInput.value = ''
  } else {
    currency.value = baseline.value.currency
    cycleInput.value = baseline.value.cycle
    perCallInput.value = baseline.value.perCall
  }
  notice.value = '已放弃未保存的本地编辑。'
}

// --- 本机核对 ---------------------------------------------------------------

function invalidateDraft() {
  ++prepGen.value
  preparation.value = null
  job.value = null
  // 未知发送命令（sendUnknown）保留，可凭 jobId+digest 回收查询。
}

function toggleGoal(id: string) {
  const index = selectedGoalIds.value.indexOf(id)
  if (index >= 0) selectedGoalIds.value.splice(index, 1)
  else if (selectedGoalIds.value.length < 20) selectedGoalIds.value.push(id)
}

async function prepare() {
  if (busy.value || locked.value || inputText.value.trim() === '') return
  if (selectionStale.value) {
    error.value = '正文已变化，记忆选择已清空：请重新选择并核对，或明确"本次不使用记忆"后再准备。'
    return
  }
  if (memoryPending.value) {
    error.value = '还有来源核对未完成；完成后才能生成核对草稿。'
    return
  }
  const requestId = crypto.randomUUID()
  const body = {
    request_id: requestId,
    purpose: purpose.value,
    input_text: inputText.value,
    selected_goal_ids: [...selectedGoalIds.value],
    expected_revision: latestRevision(),
    // The identity comes from the entry the user opened, never from free text.
    ...(props.entry?.record_id ? { record_id: props.entry.record_id } : {}),
    ...(props.entry?.recovery_scope ? { recovery_scope: props.entry.recovery_scope } : {}),
    ...(props.entry?.context
      ? { context: props.entry.context }
      : memoryContext.value
        ? { context: memoryContext.value }
        : {}),
  }
  const gen = ++prepGen.value
  await run(async () => {
    try {
      const data = await createPreparation(body)
      if (gen !== prepGen.value || !props.active) return
      if (data.job_id !== requestId) {
        error.value = '核对响应与本轮请求不一致，请重新准备。'
        return
      }
      preparation.value = data
      job.value = null
      error.value = ''
    } catch (cause) {
      if (gen !== prepGen.value || !props.active) return
      error.value = aiErrorText(cause)
    }
  })
}

async function send() {
  const prep = preparation.value
  if (!prep || !prep.sendable || busy.value || locked.value || expired.value) return
  if (memoryPending.value || selectionStale.value) {
    error.value = '记忆选择还未完成核对，或已被清空；请重新选择并核对，或明确本次不使用记忆。'
    return
  }
  const body: SendCommand = {
    request_digest: prep.request_digest,
    expected_settings_version: prep.settings_version,
    acknowledge_send: true,
  }
  const attempt: SendAttempt = { jobId: prep.job_id, key: crypto.randomUUID(), body }
  sendUnknown.value = attempt
  await runSend(attempt)
}

function queryDigest(): string | undefined {
  return sendUnknown.value?.body.request_digest
    ?? job.value?.request_digest
    ?? preparation.value?.request_digest
}

function applyJob(data: AiJobStatus): boolean {
  const expectedId = sendUnknown.value?.jobId ?? job.value?.job_id ?? preparation.value?.job_id
  const expectedDigest = queryDigest()
  if (data.job_id !== expectedId || data.request_digest !== expectedDigest) {
    error.value = '查询结果与这次请求不一致，请继续查询同一次请求。'
    return false
  }
  job.value = data
  if (data.state === 'ready' || data.state === 'failed' || data.state === 'cancelled'
    || data.state === 'stale') {
    notice.value = data.message
  }
  return true
}

async function runSend(attempt: SendAttempt) {
  await run(async () => {
    try {
      const data = await sendJob(attempt.jobId, attempt.body, attempt.key)
      // Verify response identity before touching the retained command.
      if (data.job_id !== attempt.jobId || data.request_digest !== attempt.body.request_digest) {
        error.value = '发送响应与这次请求不一致，请查询这次请求。'
        return
      }
      if (!applyJob(data)) return
      if (data.state !== 'unknown' && data.state !== 'sending') {
        sendUnknown.value = null // apply the verified outcome before releasing identity
      }
      error.value = ''
    } catch (cause) {
      if (isDefinitiveAiError(cause)) {
        sendUnknown.value = null
        error.value = aiErrorText(cause)
        await refreshJobQuietly(attempt.jobId, attempt.body.request_digest)
      } else {
        error.value = '发送结果未知：请查询这次请求，不要重复发送。'
      }
    }
  })
}

async function refreshJobQuietly(jobId: string, digest: string) {
  try {
    const data = await aiJobStatus(jobId)
    if (data.job_id === jobId && data.request_digest === digest) applyJob(data)
  } catch { /* 查询失败保留当前状态即可 */ }
}

function consumeAdoptedState() {
  // 不清费用账本、不清"结果未确认"的发送，也不碰别处的手工草稿。
  if (sendUnknown.value) return
  preparation.value = null
  job.value = null
  memoryContext.value = null
  inputText.value = ''
  selectedGoalIds.value = []
  notice.value = '已采用本次候选；这份核对草稿已结束，可返回原页面继续。'
}

// 采用前必须重新读一次，并且这次读必须仍然属于当前代次与当前核对包。
async function adoptCandidate(candidate: Record<string, unknown>) {
  const id = job.value?.job_id ?? preparation.value?.job_id
  if (!id || busy.value || locked.value) return
  if (selectionStale.value) {
    error.value = '正文已变化，记忆选择已清空：请先重新选择并核对，或明确"本次不使用记忆"。'
    return
  }
  if (memoryPending.value) {
    error.value = '还有来源核对未完成；完成后才能采用候选。'
    return
  }
  const gen = ++prepGen.value
  const expectedDigest = job.value?.request_digest
  const expectedKind = purpose.value
  await run(async () => {
    try {
      const fresh = await aiJobStatus(id)
      // 请求期间用户改了输入/重新准备/离开页面：这次结果一律作废。
      if (gen !== prepGen.value || !props.active) return
      if (fresh.job_id !== id || fresh.request_digest !== expectedDigest) {
        error.value = '这次核对内容已变化，旧候选不能采用；请重新准备。'
        return
      }
      if (
        fresh.state !== 'ready' ||
        !fresh.result ||
        fresh.result.kind !== expectedKind ||
        fresh.result.kind !== candidate.kind
      ) {
        error.value = '这次候选已不可采用（状态或用途已变化），请重新核对后再采用。'
        applyJob(fresh)
        return
      }
      // 只有把这次读应用成功，才允许把候选交出去。
      if (!applyJob(fresh)) return
      emit('adopt', fresh.result)
      // 采用已完成：这份核对包与本轮结果被消费，导航不再被它锁住。
      consumeAdoptedState()
    } catch (cause) {
      error.value = isDefinitiveAiError(cause)
        ? aiErrorText(cause)
        : '采用前的核对没有完成，请查询这次请求后再决定。'
    }
  })
}

async function queryJob() {
  const id = sendUnknown.value?.jobId ?? job.value?.job_id ?? preparation.value?.job_id
  if (!id || busy.value) return
  const gen = ++prepGen.value
  await run(async () => {
    try {
      const data = await aiJobStatus(id)
      if (gen !== prepGen.value || !props.active) return
      if (!applyJob(data)) return
      if (data.state !== 'unknown' && data.state !== 'sending') {
        sendUnknown.value = null // a definitive status resolves the command
      }
      error.value = ''
    } catch (cause) {
      if (gen !== prepGen.value || !props.active) return
      // Even AI_JOB_NOT_FOUND keeps the retained command: the only query
      // identity for a possibly billed attempt must not be dropped.
      error.value = aiErrorText(cause)
    }
  })
}

async function cancelJobAction() {
  const prep = preparation.value
  if (!prep || busy.value || sendUnknown.value) return
  const key = crypto.randomUUID()
  const gen = ++prepGen.value
  await run(async () => {
    try {
      const data = await cancelJob(prep.job_id, { request_digest: prep.request_digest }, key)
      if (gen !== prepGen.value || !props.active) return
      if (!applyJob(data)) return
      error.value = ''
    } catch (cause) {
      if (gen !== prepGen.value || !props.active) return
      error.value = aiErrorText(cause)
    }
  })
}

function discardDraft() {
  if (sendUnknown.value) return // 未知发送期间不允许放弃
  invalidateDraft()
  notice.value = '已放弃这份核对草稿，已保存的资料不受影响。'
}

async function returnToContext() {
  if (busy.value || locked.value) {
    error.value = '这次操作还需要核对结果，请先完成核对再返回。'
    return
  }
  if (props.entry) {
    discardDraft()
    abandonEdits()
    await nextTick()
  }
  emit('back')
}

defineExpose({ returnToContext })

// --- 生命周期与守卫 -----------------------------------------------------------

function onBlur() { invalidateDraft() }
function onFocus() {
  invalidateDraft()
  if (props.active && !locked.value) void loadSettings()
}
function tick() { now.value = Date.now() }

watch(() => props.active, active => {
  ++prepGen.value
  ++loadGen.value
  if (active && !locked.value) void loadSettings()
})
watch(() => props.revision, () => invalidateDraft())
// Content edits invalidate existing/in-flight ordinary drafts; old responses
// are dropped by generation, unknown commands survive.
watch([inputText, purpose, () => selectedGoalIds.value.slice()], invalidateDraft)
watch(() => settings.value?.budget.settings_version, invalidateDraft)
watch(() => props.goals, invalidateDraft, { deep: true })

watch(
  [locked, () => preparation.value !== null, dirty],
  ([isLocked, hasPrep, isDirty]) => {
    emit('draft', isLocked || hasPrep || isDirty)
    emit('preview', hasPrep)
  },
)

onMounted(() => {
  window.addEventListener('blur', onBlur)
  window.addEventListener('focus', onFocus)
  ticker = window.setInterval(tick, 15000)
  if (props.active) void loadSettings()
})
onBeforeUnmount(() => {
  ++prepGen.value
  ++loadGen.value
  window.removeEventListener('blur', onBlur)
  window.removeEventListener('focus', onFocus)
  if (ticker !== undefined) window.clearInterval(ticker)
})

const budget = computed(() => settings.value?.budget ?? null)
const currencySymbol = computed(() =>
  budget.value?.currency ? CURRENCY_SYMBOLS[budget.value.currency] ?? '' : '',
)
const missingText = computed(() =>
  (settings.value?.missing ?? []).map(item => MISSING_LABELS[item] ?? item).join('、'),
)
// 服务状态按实际 mode 说明：live 已接线，不能再说"尚未启用"；未配置才这样说。
const mode = computed(() => settings.value?.mode ?? 'unconfigured')
const isLive = computed(() => mode.value === 'live')
const headerNote = computed(() => {
  if (isLive.value) {
    return !showConfiguration.value ? '核对这次实际发送的内容与费用上限，只有你明确同意才发送。' : '配置模型、凭据和本机预算；保存设置不会发送模型请求，也不代表已连通。'
  }
  if (mode.value === 'test_fixture') return '隔离测试构造：不是真实服务，结果不代表真实效果。'
  return !showConfiguration.value ? '先写下目标；配置服务后，再核对并发送这次请求。' : '配置在线服务与支出保护；不配置也可以使用本机的目标和记录功能。'
})
const stageNote = computed(() =>
  isLive.value
    ? '保存 Key、切换额度、准备与查询都不会发送任何模型请求；只有明确同意这一次才发送。'
    : '在线调用尚未启用；保存 Key 或切换额度都不会发送任何模型请求。',
)
const stateLabel: Record<string, string> = {
  prepared: '等待发送确认', sending: '正在处理', ready: '已有本机建议',
  failed: '发送失败', unknown: '结果不确定', cancelled: '已取消', stale: '已失效',
}
</script>

<template>
  <section class="ai-panel" :aria-busy="busy">
    <header class="panel-header">
      <div>
        <h1>{{ showConfiguration ? 'AI 服务设置' : entry?.purpose==='goal_plan' ? 'AI 目标规划' : 'AI 助手' }}</h1>
        <p class="muted">{{ headerNote }}</p>
      </div>
      <button v-if="entry && configurationOpen" type="button" :disabled="subviewLocked" @click="toggleConfiguration">返回 AI 规划</button>
      <button v-else type="button" @click="returnToContext">{{ entry ? '取消本次 AI，返回' : '返回' }}</button>
    </header>

    <p v-if="error" class="error-line" role="alert">{{ error }}</p>
    <p v-if="notice" class="notice-line">{{ notice }}</p>

    <div v-if="entry && !configurationOpen" class="ai-request-service"><p>{{ isLive ? '本次使用：'+(settings?.provider ?? '')+' / '+(settings?.model ?? '') : settings?.mode==='test_fixture' ? '隔离测试服务，仅供验证' : '尚未配置在线服务，可先整理输入。' }} · 发送前会展示完整内容与费用上限。</p><button type="button" class="text-button" :disabled="subviewLocked" @click="toggleConfiguration">服务与预算设置</button></div>
    <section v-if="showConfiguration" class="block" aria-labelledby="ai-service-title">
      <h3 id="ai-service-title">服务与模型</h3>
      <p v-if="isLive">
        已配置在线服务：{{ settings?.provider ?? 'DeepSeek' }} / {{ settings?.model ?? '—' }}。
        已配置不等于已经连通或已通过鉴权；保存 Key、保存预算、准备、查询与重启都不会发送，
        只有在核对区明确同意这一次才发送。<template v-if="settings?.missing?.length">
        仍缺少：{{ missingText }}，补齐后才能发送。</template>
      </p>
      <p v-else-if="settings?.mode === 'test_fixture'">
        隔离测试构造：{{ settings.provider }} / {{ settings.model }}。这不是真实服务，结果不代表真实效果。
      </p>
      <p v-else>
        尚未配置在线服务<template v-if="settings?.missing?.length">，缺少：{{ missingText }}</template>。
        本机功能照常可用；不接通在线服务也可以保存预算计划、生成本机核对草稿。
      </p>
      <p class="muted">
        凭据：{{ settings?.has_credential ? '已保存到本机（不代表在线调用已连通）' : '未保存' }}<template
          v-if="settings && !settings.credential_supported"
        >；当前系统不支持本机安全存储</template>
      </p>
      <AiCredentialForm
        v-if="settings"
        :generation="settings.credential_generation"
        :supported="settings.credential_supported"
        :active="props.active"
        :busy="pending.size > 0"
        @change="applyCredentialStatus"
        @working="onCredentialWorking"
      />
    </section>

    <section v-if="showConfiguration" class="block" aria-labelledby="ai-budget-title">
      <h3 id="ai-budget-title">本机 AI 预算</h3>
      <p class="muted">这是待匹配服务的计划，不是已确认费用。金额精确到小数点后两位；0 表示暂停发送。</p>
      <fieldset :disabled="locked || busy" class="budget-form">
        <label>币种
          <select v-model="currency">
            <option value="">未选择（清除计划）</option>
            <option value="CNY">人民币 CNY</option>
            <option value="USD">美元 USD</option>
          </select>
        </label>
        <label>周期上限
          <input v-model="cycleInput" inputmode="decimal" placeholder="例如 20.00" />
        </label>
        <label>单次上限
          <input v-model="perCallInput" inputmode="decimal" placeholder="例如 2.00" />
        </label>
      </fieldset>
      <p v-if="(cycleInput !== '' && cycleMicros === null) || (perCallInput !== '' && perCallMicros === null)"
        class="error-line">
        金额格式不正确：最多两位小数的数字。
      </p>
      <p v-if="limitExceeded" class="error-line">
        单次上限不能超过周期上限。
      </p>
      <div class="actions">
        <button type="button" class="primary" :disabled="!savePossible || busy || locked"
          @click="saveBudget">保存预算计划</button>
        <button type="button" :disabled="!dirty || busy || locked" @click="abandonEdits">
          放弃未保存的编辑
        </button>
      </div>
      <div v-if="saveUnknown && !busy" class="unknown-box" role="alert">
        <p>
          上次保存结果未知。请重试这次保存，或查看当前用量。
          查看读数不能确认上次保存的结果。
        </p>
        <div class="actions">
          <button type="button" :disabled="busy" @click="runSave(saveUnknown)">重试这次保存</button>
          <button type="button" :disabled="busy" @click="refreshUsage">查看当前用量</button>
        </div>
      </div>
    </section>

    <details v-if="showConfiguration" class="block ai-extra-safety" aria-labelledby="ai-stage-title">
      <summary id="ai-stage-title">额外发送保护</summary><p class="muted small">这是软件额外设置的支出保护，和上方你填写的预算同时生效，按较低上限限制发送。不是充值套餐，也不是服务商账号余额。</p>
      <p v-if="stage" class="muted">
        当前阶段：{{ stage.stage === 'trial' ? '试用（累计上限 3 元）' : '月度（每月 20 元）' }}；
        单次上限 {{ formatMicros(stage.per_call_cap_micros) }}。剩余可用
        {{ formatMicros(stage.stage_available_micros) }}<template v-if="stage.pending_micros > 0"
        >（其中未确认占用 {{ formatMicros(stage.pending_micros) }}）</template>。
      </p>
      <p v-if="stage" class="muted">{{ stageNote }}</p>
      <p v-if="stage?.stage === 'trial'" class="muted">
        试用按全部历史累计 3 元计算；切换到月度后按上海自然月 20 元计算，当月已有费用仍占额度。
      </p>
      <button
        v-if="stage?.stage === 'trial'" type="button" :disabled="locked || busy"
        @click="switchToMonthly"
      >
        切换到月度额度（每月 20 元、单次 0.10 元）
      </button>
      <p v-if="stageError" class="error-line" role="alert">{{ stageError }}</p>
    </details>

    <section v-if="showConfiguration" class="block" aria-labelledby="ai-usage-title">
      <h3 id="ai-usage-title">本软件的调用记录</h3><p class="muted small">这里只记录本软件发出的请求，根据返回用量和本地报价记账。不会读取 DeepSeek 网页、账号余额或其他软件的消费；最终费用以服务商账单为准。</p>
      <dl v-if="budget" class="usage-grid">
        <div><dt>周期</dt><dd>{{ budget.period }}</dd></div>
        <div><dt>币种</dt><dd>{{ budget.currency ?? '未设置' }}</dd></div>
        <div><dt>周期上限</dt><dd>{{ formatMicros(budget.cycle_limit_micros) }}{{ currencySymbol }}</dd></div>
        <div><dt>单次上限</dt><dd>{{ formatMicros(budget.per_call_limit_micros) }}{{ currencySymbol }}</dd></div>
        <div><dt>本机已记账</dt><dd>{{ formatMicros(budget.settled_micros) }}{{ currencySymbol }}</dd></div>
        <div><dt>发送中暂占</dt><dd>{{ formatMicros(budget.reserved_micros) }}{{ currencySymbol }}</dd></div>
        <div><dt>本机可用预算</dt><dd>{{ budget.available_micros === null ? '未设置' : `${formatMicros(budget.available_micros)}${currencySymbol}` }}</dd></div>
        <div><dt>费用待核对</dt><dd>{{ budget.unverified_count }} 项</dd></div>
      </dl>
      <p v-else class="muted">还没有账本读数；首次保存预算计划后才会创建。</p>
      <p v-if="budget?.blocked" class="error-line" role="alert">
        存在超出预留的实际费用，已停止新的发送，请先核对账单。
      </p>
    </section>

    <section v-if="entry" v-show="!configurationOpen" class="block ai-planning-workspace" aria-labelledby="ai-review-title">
      <h3 id="ai-review-title">描述你想推进的目标</h3>
      <p class="muted">
        先写下目标，再选择需要参考的已有目标。下一步核对完整发送内容；只有你点击同意发送，才会调用 AI。
      </p>
      <fieldset :disabled="locked" class="review-form">
        <label>用途
          <select v-model="purpose">
            <option v-for="item in PURPOSES" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
        </label>
        <label>这次要处理的正文
          <textarea v-model="inputText" rows="4" maxlength="8000"
            placeholder="用你自己的话写下这次想让 AI 处理的内容"></textarea>
        </label>
        <fieldset class="goal-picker">
          <legend>给 AI 参考的目标（可选，最多 20 个）</legend>
          <label v-for="goal in goals" :key="goal.id" class="goal-option">
            <input type="checkbox" :checked="selectedGoalIds.includes(goal.id)"
              :disabled="!selectedGoalIds.includes(goal.id) && selectedGoalIds.length >= 20"
              @change="toggleGoal(goal.id)" />
            <span>{{ goal.title }}</span>
            <span class="muted">期限 {{ goal.deadline }}</span>
          </label>
        </fieldset>
        <p class="muted small">仅你本次勾选的目标摘要会作为背景；未勾选的目标不会加入。下一步可以查看实际发送的完整内容。</p>
        <div v-if="selectedGoalIds.length === 1" class="memory-picker" :inert="busy || locked">
          <MemoryContextPanel v-if="memoryOpen" :key="purpose + ':' + selectedGoalIds[0] + ':' + (props.entry?.record_id ?? '')" :active="props.active"
            :fixed-goal-id="selectedGoalIds[0]" :expression-source="inputText"
            :revision="latestRevision()" :write-locked="false" :source-guard-ids="guardIds"
            :on-back="omitMemories" back-label="本次不使用记忆"
            @context="applyMemoryContext" @context-pending="onContextPending"
            @selection-dropped="onSelectionDropped"
            @source-guard-add="onGuardAdd" @source-guard-clear="onGuardClear" />
          <button v-else type="button" @click="memoryOpen = true">为这次请求选择记忆</button>
        </div>
        <p v-else class="muted small">可明确选择一个已有目标，为这次请求核对记忆；默认不发送任何记忆。</p>
        <p v-if="selectionStale" class="selection-stale" role="alert">
          正文已变化，记忆选择已清空，请重新选择并核对，或明确本次不使用记忆。
        </p>
        <p v-if="memoryPending" class="muted small" role="status">所选记忆还未完成核对，请完成来源核对与选择确认，或明确取消选择后再准备。</p>
        <div class="actions">
          <button type="button" class="primary" :disabled="inputText.trim() === '' || busy || locked || memoryPending || selectionStale"
            @click="prepare">下一步：核对发送内容</button>
          <details class="ai-test-tools"><summary>连接测试（可选）</summary><button type="button" :disabled="busy || locked" @click="useSyntheticTest">填入合成测试内容（最多 0.10 元）</button></details>
        </div>
      </fieldset>
      <AiMaterialReview
        :preparation="preparation" :job="job" :busy="busy" :expired="expired"
        @send="send" @cancel="cancelJobAction" @refresh="queryJob" @discard="discardDraft"
      />
      <AiSuggestionPanel
        v-if="job?.result" :purpose="purpose" :candidate="job.result"
        :can-adopt="job.state === 'ready' && !memoryPending && !selectionStale"
        @adopt="adoptCandidate"
      />
      <div v-if="sendUnknown && !busy" class="unknown-box" role="alert">
        <p>这次发送结果不确定：请查询这次请求，或重试同一次发送，避免另建请求。</p>
        <div class="actions">
          <button type="button" :disabled="busy" @click="queryJob">查询这次请求</button>
          <button type="button" :disabled="busy" @click="runSend(sendUnknown)">重试这次发送</button>
        </div>
      </div>
      <p v-if="job" class="muted">
        当前状态：{{ stateLabel[job.state] ?? job.state }}{{ job.message ? ` — ${job.message}` : '' }}
      </p>
    </section>
  </section>
</template>

<style scoped>
.ai-panel { display: flex; flex-direction: column; gap: 18px; }
.panel-header { align-items: start; display: flex; gap: 16px; justify-content: space-between; }
.panel-header h1 { margin: 0 0 4px; }
.panel-header > div { min-width: 0; }
.panel-header > button { flex: none; white-space: nowrap; }
.panel-header p { margin: 0; }
.muted { color: var(--muted); }
.selection-stale { color: #8a2c2c; background: #fdf0f0; border: 1px solid #e7b4b4; border-radius: 6px; padding: 8px 10px; font-size: 13px; }
.error-line { color: var(--danger, #8a4b00); margin: 4px 0; }
.notice-line { color: var(--accent); margin: 4px 0; }
.block { border-top: 1px solid var(--line); padding-top: 12px; }
.block h3 { font-size: 14px; margin: 0 0 6px; }
.block > p { margin: 4px 0; }
.budget-form { border: 0; display: flex; flex-wrap: wrap; gap: 14px; margin: 8px 0; padding: 0; }
.budget-form label { display: flex; flex-direction: column; font-size: 13px; gap: 4px; }
.actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px; }
.unknown-box { border: 1px solid var(--line); margin-top: 10px; padding: 10px 12px; }
.unknown-box p { margin: 0 0 4px; }
.usage-grid { display: grid; gap: 6px 22px; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); margin: 8px 0 0; }
.usage-grid div { display: flex; gap: 8px; }
.usage-grid dt { color: var(--muted); }
.usage-grid dd { margin: 0; }
.review-form { border: 0; display: flex; flex-direction: column; gap: 10px; margin: 8px 0 0; padding: 0; }
.review-form > label { display: flex; flex-direction: column; font-size: 13px; gap: 4px; }
.goal-picker { border: 1px solid var(--line); display: flex; flex-direction: column; gap: 6px; margin: 0; padding: 10px; }
.goal-picker legend { font-size: 13px; padding: 0 4px; }
.goal-option { align-items: center; display: flex; flex-direction: row; gap: 8px; margin: 0; min-height: 44px; }
.goal-option input { flex: 0 0 18px; width: 18px; height: 18px; min-height: 18px; margin: 0; padding: 0; }
.goal-option span { min-width: 0; overflow-wrap: anywhere; }
.goal-option span:first-of-type { flex: 1; }
</style>
