<script setup lang="ts">
import { computed, nextTick, onActivated, onMounted, ref, watch } from 'vue'
import { ApiError, api, commandSender } from '../api'
import type { CalendarDay, TimeProfile, TimeProposal, TimeRule, TimeSettings, TimeSource } from '../time-api'
import CalendarOverview from './CalendarOverview.vue'
import type { SavedPlan } from '../api'
import type { DailyDraft, DailyProposal } from '../daily-api'
import { mondayOf } from '../calendar-plan'
import type { BudgetProposal } from '../budget-api'
import TimeBudgetPreview from './TimeBudgetPreview.vue'
import type { AdjustmentProposal, AdjustmentScope } from '../adjustment-api'
import PlanAdjustment from './PlanAdjustment.vue'
import CalendarImport from './CalendarImport.vue'
import RecoveryPlan from './RecoveryPlan.vue'
import type { RecoveryDiagnosis, RecoveryDiagnosisScope, RecoveryProposal, RecoveryScope } from '../recovery-api'
import type { RecordDetail } from '../record-api'
import DurationInput from './DurationInput.vue'
import { formatDuration } from '../time-units'
import { checkDraftSnapshot, isManualFormPending, leaveStateOf, limitInputsOf, limitsFromProfile, manualFormPristine, pendingLimitIndexes, restoreOutcome, sameLimitInputs, type DraftRestoreResult, type LeaveState, type ManualScheduleForm, type TimeDraftSnapshot } from '../time-draft'

const props = defineProps<{
  plans: SavedPlan[]; onProgressSaved: (revision: number) => Promise<void>
  aiAdvice?: Record<string, unknown> | null
}>()
const emit = defineEmits<{
  busy: [value: boolean]
  preview: [value: boolean]
  draft: [value: boolean]
  saved: [revision: number]
  goGoals: []
  quickGoal: []
  askAi: [scope: Record<string, unknown>]
}>()
const settingsStep = ref<'sources' | 'available' | 'review'>('sources')
const mode = ref<'schedule' | 'settings' | 'adjust'>('schedule')
const loaded = ref(false), busy = ref(false), error = ref(''), notice = ref('')
const stored = ref<TimeSettings | null>(null), sources = ref<TimeSource[]>([])
const profileEnabled = ref(false), proposal = ref<TimeProposal | null>(null)
const dailyProposal = ref<DailyProposal | null>(null), dailyStale = ref(false)
const budgetProposal = ref<BudgetProposal | null>(null), budgetStale = ref(false)
const adjustmentProposal = ref<AdjustmentProposal | null>(null), adjustmentStale = ref(false)
const recoveryDiagnosis = ref<RecoveryDiagnosis | null>(null), diagnosisStale = ref(false)
const recoveryProposal = ref<RecoveryProposal | null>(null), recoveryStale = ref(false)
const recoverySource = ref<RecordDetail | null>(null), sourceError = ref('')
const sourceReviewIds = ref<string[]>([])
const importBusy = ref(false), importPreview = ref(false)
const settingsLocked = computed(() => busy.value || importBusy.value || importPreview.value || !!proposal.value || !!dailyProposal.value || !!budgetProposal.value || !!adjustmentProposal.value || !!recoveryProposal.value)
const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date())
const week = ref(today), selected = ref(today), calendar = ref<CalendarDay[]>([])
const taskDates = ref<string[]>([])
const nextTaskDate = computed(() => taskDates.value.find(value => value >= today) ?? taskDates.value[0])
const weekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value))
const plus = (day: string, offset: number) => new Date(Date.parse(day + 'T00:00:00Z') + offset * 86400000).toISOString().slice(0, 10)
const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
function minutes(event: Event, midnightEnd = false) {
  const value = (event.target as HTMLInputElement).value
  const result = Number(value.slice(0, 2)) * 60 + Number(value.slice(3))
  return midnightEnd && result === 0 ? 1440 : result
}
const profile = ref<TimeProfile>({ timezone: 'Asia/Shanghai', from_date: '2026-10-12', until_date: '2027-10-11',
  limits: [0, 0, 0, 0, 0, 0, 0], windows: weekdays.map((_, index) => index < 5 ? [{ start: 1140, end: 1320 }] : [{ start: 540, end: 720 }]),
  light_enabled: false, light_limit: 45, busy_threshold: 360, buffer_minutes: 15, minimum_block: 15 })
const send = commandSender()
const directionContract = '<!-- THESIS: 在同一个日程页建立目标、查看一周并执行今天任务。 OWN-WORLD: 用户选定 C 暖曜专注，深墨工作面与杏橙操作。 STORY: 直接输入生成可改草案，选日期看任务，页头唯一“时间与课表”入口进入固定安排→可投入时间→影响预览，调整安排为次级入口。 FIRST VIEWPORT: 紧凑输入在七天周历上方，当日任务在其下方，唯一时间入口在页头，工具入口不上下重复。 FORM: 延续已确认的 C 暖曜工作台；普通流程排版，设置独立进入，无重复今日页或大块占位。 -->'
const day = computed(() => calendar.value.find(item => item.local_date === selected.value) ?? calendar.value[0])
/* 每周上限编辑值：null=待设置（不写假值）。外发 profile.limits 仍为整数分钟。
   清空某一格时只动输入态，不把旧业务值留在 profile.limits 里冒充当次输入。 */
const limitDrafts = ref<(number | null)[]>(Array(7).fill(null))
const limitValidity = ref(Array<boolean>(7).fill(true))
const batchValid = ref(true)
const pendingLimits = computed(() => pendingLimitIndexes(limitDrafts.value))
function setLimit(index: number, value: number | null) {
  limitDrafts.value[index] = value
  if (value !== null) profile.value.limits[index] = value
  changed()
}
/* 重复安排表单：真实待提交输入要进入草稿/离开/恢复，不只是“展开”就算脏。 */
const manualOpen = ref(false), manualName = ref(''), manualKind = ref<TimeSource['kind']>('work')
const manualStart = ref('19:00'), manualEnd = ref('20:00'), manualFrom = ref('2026-10-12'), manualUntil = ref('2027-10-11'), manualInterval = ref(1), manualDays = ref([0, 3])
const manualForm = computed<ManualScheduleForm>(() => ({
  open: manualOpen.value, name: manualName.value, kind: manualKind.value,
  start: manualStart.value, end: manualEnd.value, from_date: manualFrom.value, until_date: manualUntil.value,
  interval: manualInterval.value, days: [...manualDays.value],
}))
const manualPending = computed(() => isManualFormPending(manualForm.value))
function resetManualForm() {
  const base = manualFormPristine()
  manualOpen.value = base.open
  manualName.value = base.name
  manualKind.value = base.kind
  manualStart.value = base.start
  manualEnd.value = base.end
  manualFrom.value = base.from_date
  manualUntil.value = base.until_date
  manualInterval.value = base.interval
  manualDays.value = [...base.days]
}
/* 上限脏判定与预览校验共用同一规则：输入态 !== 已保存值（含“待设置”），且仅在启用偏好时计入。 */
const limitsDirty = computed(() => profileEnabled.value && !sameLimitInputs(limitDrafts.value, limitsFromProfile(stored.value?.profile ?? null)))
const dirty = computed(() => loaded.value && (manualPending.value || limitsDirty.value || JSON.stringify({ profile: profileEnabled.value ? profile.value : null, sources: sources.value }) !== JSON.stringify({ profile: stored.value?.profile ?? null, sources: stored.value?.sources ?? [] })))
watch(dirty, value => emit('draft', value), { immediate: true })
watch(() => stored.value?.revision, value => {
  if (recoveryDiagnosis.value && value !== recoveryDiagnosis.value.revision) diagnosisStale.value = true
  if (recoveryProposal.value && value !== recoveryProposal.value.base_revision) recoveryStale.value = true
})
async function showSchedule() {
  mode.value = 'schedule'
  await nextTick()
  document.getElementById('week-calendar-title')?.focus()
}
/* 侧栏工具入口与页头工具按钮服从同一保护：预览/草案待处理时不得切换模式，避免把待确认预览困在隐藏面板里。 */
function openPanel(target: 'settings' | 'adjust') { if (!settingsLocked.value) mode.value = target }
const inactive = computed(() => stored.value?.sources.filter(source => source.enabled).flatMap(source => source.rules.filter(rule => !rule.active && rule.from_date <= selected.value && rule.until_date >= selected.value)) ?? [])
/* 来源操作一律按稳定ID定位（source_id ?? origin_key），同名课表绝不按名称合并或删除。 */
const sourceKey = (source: TimeSource) => source.source_id ?? source.origin_key ?? source.name
const sourceShortId = (source: TimeSource) => {
  const raw = source.source_id ?? source.origin_key ?? ''
  return raw ? raw.replace(/^manual-/, '').slice(0, 8) : ''
}
const enabledSources = computed(() => sources.value.filter(source => source.enabled))
const unusedSources = computed(() => sources.value.filter(source => !source.enabled))
const pendingRemovalKey = ref('')
function askRemove(source: TimeSource) { pendingRemovalKey.value = sourceKey(source) }
function cancelRemove() { pendingRemovalKey.value = '' }
/* 可恢复移除：只把 enabled 置 false，完整来源继续随预览提交；不 splice 已保存来源（后端 SOURCE_REMOVAL_UNSUPPORTED），不声称永久删除。 */
function confirmRemove(source: TimeSource) {
  if (sourceKey(source) !== pendingRemovalKey.value) return
  source.enabled = false
  pendingRemovalKey.value = ''
  changed()
  notice.value = `「${source.name}」已移出启用列表，这是可恢复移除：完整来源保留在“未使用来源”。预览并确认保存后生效；目标、任务和已确认预算不会改动。`
}
function restoreSource(source: TimeSource) {
  source.enabled = true
  pendingRemovalKey.value = ''
  changed()
  notice.value = `「${source.name}」已放回启用列表。预览并确认保存后生效。`
}
function removeDraftSource(source: TimeSource) {
  const index = sources.value.indexOf(source)
  if (index >= 0) sources.value.splice(index, 1)
  pendingRemovalKey.value = ''
  changed()
}
const parseClock = (value: string) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3))
/* 星期批量：选中周几 → 批量设置时段与每日上限；个别星期仍可逐行微调。 */
const profileWeekdays = ref<number[]>([])
const profileBatchLimit = ref<number | null>(null)
const profileBatchStart = ref('19:00'), profileBatchEnd = ref('20:00'), profileBatchHint = ref('')
function applyProfileBatch() {
  if (!batchValid.value) { profileBatchHint.value = '请先修正批量时长。'; return }
  const selected = profileWeekdays.value
  profileBatchHint.value = ''
  if (!selected.length) { profileBatchHint.value = '请先选择星期。'; return }
  const start = parseClock(profileBatchStart.value), rawEnd = parseClock(profileBatchEnd.value)
  const end = rawEnd === 0 ? 1440 : rawEnd
  if (start === end) { profileBatchHint.value = '批量时段的开始和结束不能相同。'; return }
  for (const index of selected) {
    if (profileBatchLimit.value !== null) {
      profile.value.limits[index] = profileBatchLimit.value
      limitDrafts.value[index] = profileBatchLimit.value
    }
    profile.value.windows[index] = [{ start, end }]
  }
  changed()
  profileBatchHint.value = `已把时段 ${profileBatchStart.value}–${profileBatchEnd.value}${profileBatchLimit.value !== null ? ' 与每日上限 ' + formatDuration(profileBatchLimit.value) : ''} 设到 ${selected.map(index => weekdays[index]).join('、')}。已确认的日期预算不受影响。`
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; emit('busy', true); error.value = ''; notice.value = ''
  try { await action() } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '操作失败，请保留输入并重试。'
    if (cause instanceof ApiError && cause.code === 'ENDPOINT_NOT_FOUND') error.value = '这项保存功能需要载入新版本地服务，草案已保留。'
    if (cause instanceof ApiError && Array.isArray(cause.details.days)) error.value += ' 日期：' + cause.details.days.map(day => (day as { local_date: string }).local_date).join('、') + '。'
  }
  finally { busy.value = false; emit('busy', false) }
}
async function readCalendar() {
  const start = mondayOf(week.value)
  const data = await api<{ items: CalendarDay[]; task_dates: string[]; revision: number }>(`/api/time-calendar?from_date=${start}&until_date=${plus(start, 6)}`)
  if (stored.value && data.revision !== stored.value.revision) throw new Error('数据已变化，请点击重新读取，保留草案后再预览。')
  calendar.value = data.items
  taskDates.value = data.task_dates
}
async function load() {
  const data = await api<TimeSettings>('/api/time-settings')
  stored.value = data; sources.value = clone(data.sources)
  profileEnabled.value = data.profile !== null
  if (data.profile) profile.value = clone(data.profile)
  limitDrafts.value = stored.value?.profile ? profile.value.limits.slice() : Array(7).fill(null)
  await readCalendar()
  if (!calendar.value.some(item => item.tasks.length) && nextTaskDate.value) {
    week.value = nextTaskDate.value; selected.value = nextTaskDate.value; await readCalendar()
  }
  loaded.value = true
  if (!day.value?.tasks.length) selected.value = calendar.value.find(item => item.tasks.length)?.local_date ?? selected.value
}
function setImportBusy(value: boolean) { importBusy.value = value; emit('busy', value) }
function setImportPreview(value: boolean) { importPreview.value = value; emit('preview', value) }
async function imported(revision: number) {
  error.value = ''; notice.value = '日程已保存，目标与日期预算保持。可在周视图核对固定日程，再另行核对预算。'
  emit('saved', revision)
  try { await load(); await props.onProgressSaved(revision); await showSchedule() }
  catch (cause) { notice.value = '日程已保存，但刷新读取失败，请点击“重新读取”核对最新安排。'; throw cause }
}
async function updateTask(taskId: string, status: 'done' | 'todo') {
  await run(async () => {
    const result = await send<{ revision: number }>(`/api/tasks/${taskId}/status`, { status, expected_revision: stored.value!.revision })
    stored.value!.revision = result.revision
    for (const item of calendar.value) for (const task of item.tasks) if (task.task_id === taskId) task.status = status
    notice.value = status === 'done' ? '整项任务已标记完成；各日期同步显示，原计划用时保持不变。' : '任务已恢复为待完成。'
    try { await readCalendar(); await props.onProgressSaved(result.revision) }
    catch { notice.value += ' 已保存，但刷新失败，请重新读取。' }
  })
}
function invalidateDaily() { if (dailyProposal.value) dailyStale.value = true }
function invalidateBudget() { if (budgetProposal.value) budgetStale.value = true }
function invalidateAdjustment() { if (adjustmentProposal.value) adjustmentStale.value = true }
function invalidateRecovery(kind: 'diagnosis' | 'proposal') {
  if (kind === 'diagnosis' && recoveryDiagnosis.value) diagnosisStale.value = true
  if (recoveryProposal.value) recoveryStale.value = true
}
function recoveryFailed(cause: unknown) {
  if (cause instanceof ApiError && ['REVISION_CONFLICT', 'PROPOSAL_CONTENT_CHANGED', 'PROPOSAL_EXPIRED', 'PROPOSAL_NOT_PENDING', 'RECOVERY_TASK_SCOPE'].includes(cause.code)) {
    diagnosisStale.value = true; recoveryStale.value = true
  }
}
async function diagnoseRecovery(scope: RecoveryDiagnosisScope) {
  await run(async () => {
    try {
      // Refresh the revision without discarding a user's unsaved time draft.
      const current = await refreshSavedTime()
      const result = await send<RecoveryDiagnosis>('/api/plan-recovery-diagnosis', { ...scope, expected_revision: current.revision })
      if (!result.diagnosis_digest || !Array.isArray(result.past_tasks) || result.revision !== current.revision) throw new Error('诊断读取不完整，请保留输入并重试。')
      recoveryDiagnosis.value = result; diagnosisStale.value = false
      recoverySource.value = null; sourceError.value = ''; sourceReviewIds.value = []
      if (recoveryProposal.value) recoveryStale.value = true
      notice.value = '已读取当前确认事实；没有记录的日期保持未知。请明确选入需要恢复的过去任务。'
    } catch (cause) { diagnosisStale.value = true; recoveryStale.value = true; throw cause }
  })
}
async function previewRecovery(scope: RecoveryScope) {
  if (!recoveryDiagnosis.value || diagnosisStale.value) return
  await run(async () => {
    try {
      const result = await send<{ proposal: RecoveryProposal }>('/api/plan-recovery-proposals', {
        ...scope, diagnosis_digest: recoveryDiagnosis.value!.diagnosis_digest, expected_revision: stored.value!.revision,
        replaces_proposal_id: recoveryProposal.value?.base_revision === stored.value!.revision ? recoveryProposal.value.id : null,
      })
      if (result.proposal.kind !== 'plan_recovery' || !result.proposal.options.length) throw new Error('恢复预览不完整，请保留选择并更新本地服务。')
      recoveryProposal.value = result.proposal; recoveryStale.value = false; emit('preview', true)
    } catch (cause) { recoveryFailed(cause); throw cause }
  })
}
async function confirmRecovery(optionId: string) {
  const current = recoveryProposal.value, option = current?.options.find(item => item.option_id === optionId)
  if (!current || !option || recoveryStale.value || diagnosisStale.value || sourceReviewIds.value.length || current.state !== 'pending' || !option.impact.complete || !option.changes.plans.length) return
  await run(async () => {
    try {
      const result = await send<{ revision: number; plan_versions: unknown[]; changed_tasks: number }>(`/api/proposals/${current.id}/confirm`, {
        option_id: option.option_id, payload_digest: option.payload_digest, expected_revision: current.base_revision,
      })
      stored.value!.revision = result.revision; recoveryProposal.value = null; recoveryStale.value = false
      diagnosisStale.value = true; emit('preview', false); emit('saved', result.revision)
      notice.value = `已恢复 ${result.plan_versions.length} 个目标、${result.changed_tasks} 项任务。完整分钟、任务状态、已确认事实和旧计划版本保留。`
      try { await Promise.all([readCalendar(), props.onProgressSaved(result.revision)]); await showSchedule() }
      catch { notice.value += ' 已保存，但刷新读取失败，请重新读取。' }
    } catch (cause) { recoveryFailed(cause); throw cause }
  })
}
async function rejectRecovery() {
  if (!recoveryProposal.value) return
  await run(async () => {
    try { await send(`/api/proposals/${recoveryProposal.value!.id}/reject`) }
    catch (cause) { if (!(cause instanceof ApiError) || !['PROPOSAL_EXPIRED', 'PROPOSAL_NOT_PENDING'].includes(cause.code)) throw cause }
    recoveryProposal.value = null; recoveryStale.value = false; emit('preview', false)
    notice.value = '已放弃恢复预览，原计划和未保存时间草案保持。'
  })
}
async function openRecoverySource(recordId: string) {
  await run(async () => {
    recoverySource.value = null; sourceError.value = ''
    try {
      const result = await api<RecordDetail>(`/api/records/${recordId}`)
      if (result.record.id !== recordId) throw new Error('来源读取不完整，请重试。')
      recoverySource.value = result
      sourceReviewIds.value = sourceReviewIds.value.filter(id => id !== recordId)
      const expected = recoveryDiagnosis.value?.facts.find(fact => fact.record_id === recordId)
      if (result.revision !== recoveryDiagnosis.value?.revision || result.record.superseded_by_id || result.record.confirmed_fact?.valid !== 1 || result.record.confirmed_fact?.id !== expected?.fact_id) {
        diagnosisStale.value = true; recoveryStale.value = true
        notice.value = '来源或计划已变化，请重新读取诊断并核对。已保存原文仍可追溯。'
      }
    } catch (cause) {
      sourceError.value = cause instanceof Error ? cause.message : '本机来源暂时无法读取'
      if (!sourceReviewIds.value.includes(recordId)) sourceReviewIds.value.push(recordId)
      throw cause
    }
  })
}
function closeRecoverySource() { recoverySource.value = null; sourceError.value = '' }
async function refreshSavedTime() {
  const hadDraft = dirty.value, previousRevision = stored.value?.revision
  const current = await api<TimeSettings>('/api/time-settings')
  stored.value = current
  if (!hadDraft) {
    sources.value = clone(current.sources); profileEnabled.value = current.profile !== null
    if (current.profile) profile.value = clone(current.profile)
    limitDrafts.value = stored.value?.profile ? profile.value.limits.slice() : Array(7).fill(null)
  }
  if (current.revision !== previousRevision) await props.onProgressSaved(current.revision)
  return current
}
async function previewAdjustment(scope: AdjustmentScope) {
  await run(async () => {
    const result = await send<{proposal: AdjustmentProposal}>('/api/plan-adjustment-proposals', {
      ...scope, expected_revision: stored.value!.revision,
      replaces_proposal_id: adjustmentProposal.value?.base_revision===stored.value!.revision ? adjustmentProposal.value.id : null,
    })
    if(result.proposal.kind!=='plan_adjustment' || !result.proposal.options[0]) throw new Error('调整预览不完整，请保留草案并更新本地服务。')
    adjustmentProposal.value=result.proposal; adjustmentStale.value=false; emit('preview',true)
  })
}
async function confirmAdjustment() {
  if(!adjustmentProposal.value || adjustmentStale.value || adjustmentProposal.value.state!=='pending') return
  await run(async () => {
    const current=adjustmentProposal.value!, option=current.options[0]!
    const result=await send<{revision: number; plan_versions: unknown[]; changed_tasks: number}>(`/api/proposals/${current.id}/confirm`, {
      option_id:option.option_id,payload_digest:option.payload_digest,expected_revision:current.base_revision,
    })
    stored.value!.revision=result.revision; adjustmentProposal.value=null; adjustmentStale.value=false; emit('preview',false); emit('saved',result.revision)
    notice.value=`已调整 ${result.plan_versions.length} 个目标、${result.changed_tasks} 项任务，完整工作量和旧计划版本保留。`
    try { await Promise.all([readCalendar(),props.onProgressSaved(result.revision)]); await showSchedule() }
    catch { notice.value+=' 已保存，但刷新失败，请重新读取。' }
  })
}
async function rejectAdjustment() {
  if(!adjustmentProposal.value) return
  await run(async () => {
    try { await send(`/api/proposals/${adjustmentProposal.value!.id}/reject`) }
    catch(cause) { if(!(cause instanceof ApiError) || !['PROPOSAL_EXPIRED','PROPOSAL_NOT_PENDING'].includes(cause.code)) throw cause }
    adjustmentProposal.value=null; adjustmentStale.value=false; emit('preview',false)
    notice.value='已退出调整预览，原计划和未保存时间设置保持。'
  })
}
async function previewBudget(period: { from_date: string; until_date: string }) {
  await run(async () => {
    const result = await send<{ proposal: BudgetProposal }>('/api/time-budget-proposals', {
      ...period, expected_revision: stored.value!.revision,
      replaces_proposal_id: budgetProposal.value?.base_revision === stored.value!.revision ? budgetProposal.value.id : null,
    })
    if (result.proposal.kind !== 'time_budget' || !result.proposal.options[0]) throw new Error('预算预览不完整，请保留草案并更新本地服务。')
    budgetProposal.value = result.proposal; budgetStale.value = false; emit('preview', true)
  })
}
async function confirmBudget() {
  if (!budgetProposal.value || budgetStale.value || budgetProposal.value.state !== 'pending') return
  await run(async () => {
    const current = budgetProposal.value!, option = current.options[0]!
    const result = await send<{ revision: number; budget_dates: string[]; unresolved_days: string[] }>(`/api/proposals/${current.id}/confirm`, {
      option_id: option.option_id, payload_digest: option.payload_digest, expected_revision: current.base_revision,
    })
    stored.value!.revision = result.revision
    budgetProposal.value = null; budgetStale.value = false; emit('preview', false); emit('saved', result.revision)
    notice.value = `已采用 ${result.budget_dates.length} 天日期预算。${result.unresolved_days.length ? result.unresolved_days.length + ' 天任务仍需核对；' : ''}任务日期与完整工作量保留。`
    try { await Promise.all([readCalendar(), props.onProgressSaved(result.revision)]); await showSchedule() }
    catch { notice.value += ' 已保存，但刷新失败，请重新读取。' }
  })
}
async function rejectBudget() {
  if (!budgetProposal.value) return
  await run(async () => {
    try { await send(`/api/proposals/${budgetProposal.value!.id}/reject`) }
    catch (cause) {
      if (!(cause instanceof ApiError) || !['PROPOSAL_EXPIRED', 'PROPOSAL_NOT_PENDING'].includes(cause.code)) throw cause
    }
    budgetProposal.value = null; budgetStale.value = false; emit('preview', false)
    notice.value = '已退出预算预览，日期范围与未保存设置保留；可重新核对。'
  })
}
async function previewDaily(draft: DailyDraft) {
  await run(async () => {
    const { goal_id, ...fields } = draft
    const result = await send<{ proposal: DailyProposal }>(`/api/goals/${goal_id}/daily-proposals`, {
      ...fields, expected_revision: stored.value!.revision,
      replaces_proposal_id: dailyProposal.value?.base_revision === stored.value!.revision ? dailyProposal.value.id : null,
    })
    if (result.proposal.kind !== 'daily_plan' || result.proposal.state !== 'pending' || result.proposal.options[0]?.changes.goal_id !== goal_id) throw new Error('每日计划的预览不完整，请保留草案并更新本地服务。')
    dailyProposal.value = result.proposal; dailyStale.value = false; emit('preview', true)
  })
}
async function confirmDaily() {
  if (!dailyProposal.value || dailyStale.value) return
  await run(async () => {
    const current = dailyProposal.value!, option = current.options[0]!
    const result = await send<{ revision: number }>(`/api/proposals/${current.id}/confirm`, {
      option_id: option.option_id, payload_digest: option.payload_digest, expected_revision: current.base_revision,
    })
    stored.value!.revision = result.revision
    dailyProposal.value = null; dailyStale.value = false; emit('preview', false); emit('saved', result.revision)
    notice.value = `每日安排已保存：${option.impact.practice_days} 天，每天 ${option.impact.practice_minutes} 分钟，可分别完成；旧计划已保留。`
    try { await Promise.all([readCalendar(), props.onProgressSaved(result.revision)]) }
    catch { notice.value += ' 已保存，但刷新失败，请重新读取。' }
  })
}
async function rejectDaily() {
  if (!dailyProposal.value) return
  await run(async () => {
    let ended = ''
    try { await send(`/api/proposals/${dailyProposal.value!.id}/reject`) }
    catch (cause) {
      if (cause instanceof ApiError && cause.code === 'PROPOSAL_EXPIRED') ended = '保存预览已过期，已退出；每日草案仍保留，可重新生成。'
      else if (cause instanceof ApiError && cause.code === 'PROPOSAL_NOT_PENDING') ended = '保存预览已处理，已退出；草案保留，请重新读取已保存状态。'
      else throw cause
    }
    dailyProposal.value = null; dailyStale.value = false; emit('preview', false)
    notice.value = ended || '已放弃保存预览，每日草案保留，原计划未改变。'
  })
}
async function locateTasks() {
  if (!nextTaskDate.value) return
  await goToDate(nextTaskDate.value)
}
function changed() { proposal.value = null; emit('preview', false) }
function addManual() {
  if (!manualName.value.trim() || !manualDays.value.length || manualStart.value === manualEnd.value) { error.value = '请填写名称、重复星期和不同的起止时间。'; return }
  const parse = (value: string) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3))
  const rule: TimeRule = { rule_key: 'repeat', title: manualName.value.trim(), days: [...manualDays.value], start: parse(manualStart.value), end: parse(manualEnd.value), from_date: manualFrom.value, until_date: manualUntil.value, interval: manualInterval.value, active: true, excluded_dates: [], teacher: '', location: '', week_label: '', periods: [], review_notes: [] }
  sources.value.push({ source_id: null, origin_key: 'manual-' + crypto.randomUUID(), name: rule.title, kind: manualKind.value, enabled: true, from_date: rule.from_date, until_date: rule.until_date, requires_coverage: false, origin: '手动重复安排', notes: [], rules: [rule] })
  resetManualForm(); changed(); notice.value = '重复安排已加入草案，请预览并确认。'
}
async function preview() {
  if (profileEnabled.value && !limitValidity.value.every(Boolean)) {
    error.value = '请先修正每日上限中的无效时长，旧值不会代替本次输入提交。'
    return
  }
  const pending = pendingLimits.value.map(index => weekdays[index])
  if (profileEnabled.value && pending.length) {
    error.value = `${pending.join('、')}的每日上限待设置：请填写分钟数，0 表示当天不安排。清空不等于 0，也不等于沿用上次保存的分钟数。`
    return
  }
  await run(async () => {
    const result = await send<{ proposal: TimeProposal }>('/api/time-proposals', { profile: profileEnabled.value ? profile.value : null, sources: sources.value, expected_revision: stored.value!.revision })
    proposal.value = result.proposal; emit('preview', true)
  })
}
async function confirm() {
  await run(async () => {
    const option = proposal.value!.options[0]!
    const result = await send<{ revision: number }>(`/api/proposals/${proposal.value!.id}/confirm`, { option_id: option.option_id, payload_digest: option.payload_digest, expected_revision: proposal.value!.base_revision })
    proposal.value = null; emit('preview', false); emit('saved', result.revision)
    notice.value = '来源与投入偏好已保存在本机，重启后可读取。移出启用列表的来源保留在“未使用来源”，可随时恢复。目标、任务与已确认预算未改动；日期预算可在“调整安排”重新核对。'
    try { await load(); await showSchedule() } catch { loaded.value = false; notice.value = '已保存，但刷新失败，请点击重新读取查看本机设置。' }
  })
}
async function reject() {
  await run(async () => { await send(`/api/proposals/${proposal.value!.id}/reject`); proposal.value = null; emit('preview', false); notice.value = '已放弃预览，草案仍保留，已保存数据未改变。' })
}
async function jump(offset: number) {
  await goToDate(plus(mondayOf(week.value), offset * 7))
}
async function goToDate(target: string) {
  await run(async () => {
    const previous = week.value
    week.value = target
    try { await readCalendar(); selected.value = target } catch (cause) { week.value = previous; throw cause }
  })
}
/* —— 时间草稿接点（共同接口）：只恢复输入，不落盘、不授权保存；旧 revision 恢复后必须重核。 —— */
const anyPreviewOpen = () => importPreview.value || !!proposal.value || !!dailyProposal.value || !!budgetProposal.value || !!adjustmentProposal.value || !!recoveryProposal.value
function exportDraft(): TimeDraftSnapshot | null {
  if (!loaded.value || !dirty.value) return null
  const manual_form: ManualScheduleForm | null = manualPending.value
    ? { ...clone(manualForm.value), open: true }
    : null
  return {
    schema_version: 1,
    base_revision: stored.value!.revision,
    sources: clone(sources.value),
    profile_enabled: profileEnabled.value,
    profile: clone(profile.value),
    // 输入态必须随快照走：清空成“待设置”的格子不能靠 profile.limits 的旧值恢复
    limit_inputs: clone(limitDrafts.value),
    panel: mode.value,
    selected_date: selected.value,
    manual_form,
  }
}
async function restoreDraft(snapshot: unknown): Promise<DraftRestoreResult> {
  const outcome = restoreOutcome({
    snapshot,
    currentRevision: stored.value?.revision ?? -1,
    loaded: loaded.value,
    busy: busy.value || importBusy.value,
    preview: anyPreviewOpen(),
  })
  if (outcome.status === 'rejected') return outcome
  // 先完整验证拿到新副本，再一次性应用：验证不过时下面一行都不会执行，现有输入保持不变
  const checked = checkDraftSnapshot(snapshot)
  if (!checked.ok) return { status: 'rejected', message: `快照格式不完整（${checked.reason}），未恢复任何输入。` }
  const draft = checked.snapshot
  const nextProfile = draft.profile ? clone(draft.profile) : clone(profile.value)
  const nextLimits = limitInputsOf(draft)
  // 非待设置的格子同步进 profile.limits；待设置(null) 不写假值，继续留在输入态里
  for (const [index, value] of nextLimits.entries()) if (value !== null) nextProfile.limits[index] = value
  const nextForm = draft.manual_form
  // 以上都是纯赋值，不会再抛错
  sources.value = draft.sources
  profileEnabled.value = draft.profile_enabled
  profile.value = nextProfile
  limitDrafts.value = nextLimits
  mode.value = draft.panel
  selected.value = draft.selected_date
  if (nextForm) {
    manualOpen.value = nextForm.open
    manualName.value = nextForm.name
    manualKind.value = nextForm.kind
    manualStart.value = nextForm.start
    manualEnd.value = nextForm.end
    manualFrom.value = nextForm.from_date
    manualUntil.value = nextForm.until_date
    manualInterval.value = nextForm.interval
    manualDays.value = [...nextForm.days]
  } else {
    resetManualForm()
  }
  pendingRemovalKey.value = ''
  changed()
  return outcome
}
function getLeaveState(): LeaveState {
  if (profileEnabled.value && !limitValidity.value.every(Boolean)) {
    return { kind: 'dirty', reason: '每日上限中有无效时长，请修正或清空后再保存草稿。', canPersist: false }
  }
  return leaveStateOf({
    loaded: loaded.value,
    busy: busy.value || importBusy.value,
    preview: anyPreviewOpen(),
    dirty: dirty.value,
  })
}
defineExpose({ exportDraft, restoreDraft, getLeaveState })
onMounted(() => run(load))
onActivated(() => { if (loaded.value) void run(async () => { await refreshSavedTime(); await readCalendar() }) })
</script>

<template>
  <div hidden v-html="directionContract"></div>

  <p v-if="error" class="time-error" role="alert">{{ error }}</p><p v-if="notice" class="time-notice" role="status">{{ notice }}</p>
  <p v-if="!loaded && !error" role="status">正在读取本机时间设置…</p>
  <template v-if="loaded">
    <div v-show="mode==='schedule'" class="schedule-home">
    <CalendarOverview :calendar="calendar" :selected="selected" :today="today" :busy="busy || importBusy || importPreview || !!proposal || !!budgetProposal || !!adjustmentProposal || !!recoveryProposal" :has-task-dates="!!taskDates.length" :inactive="inactive" :plans="plans" :profile="stored?.profile ?? null" :daily-proposal="dailyProposal" :daily-stale="dailyStale" @prepare-daily="previewDaily" @confirm-daily="confirmDaily" @reject-daily="rejectDaily" @invalidate-daily="invalidateDaily" @select="selected=$event" @jump="jump" @locate="locateTasks" @go="goToDate" @task="updateTask" @new-goal="emit('quickGoal')" @open-goals="emit('goGoals')" @open-time="openPanel('settings')" @open-adjust="openPanel('adjust')">
      <template #masthead-tools>
        <div class="schedule-tools"><button :disabled="settingsLocked || !loaded" @click="mode='settings'">时间与课表<span v-if="dirty" class="draft-dot" aria-label="有未保存更改"> ·</span></button><details class="schedule-tools-more"><summary>更多</summary><div><button :disabled="settingsLocked || !loaded" @click="mode='adjust'">调整安排</button><button :disabled="settingsLocked" @click="run(load)">{{ dirty ? '放弃草案并重新读取' : '刷新日程' }}</button></div></details></div>
      </template>
    </CalendarOverview>
      <slot></slot>
    </div>
    <div v-show="mode==='settings'" class="schedule-settings">
      <div class="schedule-panel-heading"><h2>时间与课表</h2><div class="secondary-actions"><slot name="settings-actions"></slot><button :disabled="settingsLocked" @click="showSchedule">返回日程</button></div></div>
    <p class="flow-intro">按顺序三步：固定安排 → 可投入时间 → 影响预览。每一步保存只影响本步写明的内容。</p>
    <nav class="time-steps" aria-label="时间设置步骤"><button :aria-current="settingsStep==='sources' ? 'step' : undefined" @click="settingsStep='sources'">1 固定安排</button><button :aria-current="settingsStep==='available' ? 'step' : undefined" @click="settingsStep='available'">2 可投入时间</button><button :aria-current="settingsStep==='review' ? 'step' : undefined" @click="settingsStep='review'">3 核对保存</button></nav><section v-show="settingsStep==='sources'" class="time-step" aria-labelledby="time-step-fixed-title">
      <div class="section-heading"><h2 id="time-step-fixed-title">1 · 固定安排</h2><span class="muted small">{{ sources.filter(item => item.enabled).length }} 个启用中<span v-if="sources.some(item => !item.enabled)"> · {{ sources.filter(item => !item.enabled).length }} 个未使用</span></span></div>
      <p class="muted small">导入课表或手动记录课程、班表等固定日程；没有课表可以留空。</p>
      <p class="step-impact"><strong>这一步保存影响：</strong>只更新本机日程来源（含启用 / 停用）。目标、任务和已确认日期预算保持不变。</p>
    <CalendarImport :sources="stored?.sources ?? []" :revision="stored!.revision" :selected="selected" :dirty="dirty" :blocked="busy || !!proposal || !!dailyProposal || !!budgetProposal || !!adjustmentProposal || !!recoveryProposal" :on-saved="imported" @busy="setImportBusy" @preview="setImportPreview" />
    <section class="source-surface"><div class="section-heading"><h2>我的时间来源</h2><span class="muted small">按来源编号区分同名课表；移出启用列表可恢复</span></div>
      <div v-for="source in enabledSources" :key="sourceKey(source)" class="source-row">
        <div class="source-check"><span><strong>{{ source.name }}</strong><small>{{ source.origin }} · {{ source.from_date }} 至 {{ source.until_date }}<template v-if="sourceShortId(source)"> · 编号 {{ sourceShortId(source) }}</template><br>{{ source.calendar ? source.calendar.events.length + " 项已导入日程" : source.rules.filter(rule=>rule.active).length + " 条有效规则，" + source.rules.filter(rule=>!rule.active).length + " 条非本周记录" }}</small></span></div>
        <div class="source-actions"><span class="muted small">{{ source.source_id ? '已保存' : '草案' }}</span><button v-if="source.source_id" class="text-button" :disabled="settingsLocked" @click="askRemove(source)">移出启用列表</button><button v-else class="text-button" :disabled="settingsLocked" @click="removeDraftSource(source)">取消这条草案</button></div>
        <div v-if="pendingRemovalKey === sourceKey(source)" class="remove-confirm" role="alertdialog" aria-label="确认移出启用列表">
          <p>把「{{ source.name }}」（编号 {{ sourceShortId(source) }}）移出启用列表。<strong>这是可恢复移除</strong>：完整来源与规则保留在下方“未使用来源”，随时可恢复；不会删除原日历文件，也不是永久删除。</p>
          <p class="muted small">确认保存后这份来源不再占用时间；之后的日期预算需要重新核对。目标、任务与已确认预算不会自动改动。</p>
          <div class="secondary-actions"><button :disabled="settingsLocked" @click="confirmRemove(source)">确认移出启用列表</button><button class="text-button" :disabled="settingsLocked" @click="cancelRemove">取消</button></div>
        </div>
        <details v-if="source.notes.length"><summary>来源说明</summary><p v-for="note in source.notes" :key="note" class="muted small">{{ note }}</p></details>
      </div>
      <p v-if="!enabledSources.length" class="muted small">当前没有启用中的时间来源；可导入课表或添加重复安排。</p>
      <section v-if="unusedSources.length" class="unused-sources" aria-labelledby="unused-sources-title">
        <div class="section-heading"><h3 id="unused-sources-title">未使用来源</h3><span class="muted small">完整保留，可恢复</span></div>
        <p class="muted small">这里是从启用列表移出的来源：记录与规则仍在本机保存，重启后也能恢复。这不是已删除列表。</p>
        <div v-for="source in unusedSources" :key="sourceKey(source)" class="source-row">
          <div class="source-check"><span><strong>{{ source.name }}</strong><small>{{ source.origin }} · {{ source.from_date }} 至 {{ source.until_date }}<template v-if="sourceShortId(source)"> · 编号 {{ sourceShortId(source) }}</template><br>{{ source.calendar ? source.calendar.events.length + " 项已导入日程" : source.rules.filter(rule=>rule.active).length + " 条有效规则，" + source.rules.filter(rule=>!rule.active).length + " 条非本周记录" }}</small></span></div>
          <div class="source-actions"><span class="muted small">{{ source.source_id ? '已保存 · 未使用' : '草案 · 未使用' }}</span><button :disabled="settingsLocked" @click="restoreSource(source)">恢复使用</button><button v-if="!source.source_id" class="text-button" :disabled="settingsLocked" @click="removeDraftSource(source)">取消这条草案</button></div>
        </div>
      </section>
      <div class="secondary-actions"><button :disabled="settingsLocked" @click="manualOpen = !manualOpen">添加重复安排</button><span class="muted small">课表或日历文件可在上方导入</span></div>
      <form v-if="manualOpen" class="manual-form" @submit.prevent="addManual"><h3>新的重复安排</h3><div class="field-grid"><label>名称<input v-model="manualName" required maxlength="160"></label><label>类型<select v-model="manualKind"><option value="work">工作 / 班表</option><option value="course">课程</option><option value="rest">休息 / 个人</option></select></label><label>开始<input v-model="manualStart" type="time" required></label><label>结束<input v-model="manualEnd" type="time" required></label><label>生效日期<input v-model="manualFrom" type="date" required></label><label>结束日期<input v-model="manualUntil" type="date" required></label><label>间隔<select v-model.number="manualInterval"><option :value="1">每周</option><option :value="2">隔周</option></select></label></div><fieldset><legend>重复星期</legend><label v-for="(name,index) in weekdays" :key="name" class="day-check"><input v-model="manualDays" type="checkbox" :value="index">{{ name }}</label></fieldset><p class="muted small">结束早于开始时按跨午夜处理。规则只在生效范围内重复。</p><p v-if="manualPending" class="muted small" role="status">这些填写尚未加入草案，离开时会一并保留为时间草稿。</p><button type="submit" :disabled="settingsLocked">加入草案</button><button type="button" class="text-button" :disabled="settingsLocked" @click="resetManualForm">放弃填写</button></form>
    </section>
    </section>
    <section v-show="settingsStep==='available'" class="time-step" aria-labelledby="time-step-available-title">
      <div class="section-heading"><h2 id="time-step-available-title">2 · 可投入时间</h2><span class="muted small">{{ dirty ? '有未保存的更改' : '已保存设置' }}</span></div>
      <p class="muted small">这里设置的是<b>所有目标共享</b>的每周可投入时间：固定安排之外，你愿意投入成长任务的时间。某个目标每天需要多少时间由该目标的任务估时决定，两者分开填写。</p>
      <p class="step-impact"><strong>这一步保存影响：</strong>保存投入偏好，用于之后计算建议预算与练习空档。不会覆盖已确认的日期预算，也不改任何目标计划。</p>
      <form @submit.prevent="preview"><fieldset :disabled="settingsLocked"><label class="check-label"><input v-model="profileEnabled" type="checkbox" @change="changed">保存我的投入偏好</label><p class="muted small">下方每周上限与时段按实际情况修改；确认保存后生效。</p><template v-if="profileEnabled"><div class="field-grid"><label>开始日期<input v-model="profile.from_date" type="date" required></label><label>结束日期<input v-model="profile.until_date" type="date" required></label></div>
      <div class="weekday-batch">
        <div class="weekday-picker" role="group" aria-label="选择星期批量设置时段与上限">
          <span class="picker-label">选择星期</span>
          <div class="picker-days"><label v-for="(label,index) in weekdays" :key="label" class="day-check"><input v-model="profileWeekdays" type="checkbox" :value="index">{{ label }}</label></div>
          <div class="picker-shortcuts"><button type="button" :disabled="settingsLocked" @click="profileWeekdays=[0,1,2,3,4]">工作日</button><button type="button" :disabled="settingsLocked" @click="profileWeekdays=[5,6]">周末</button><button type="button" :disabled="settingsLocked" @click="profileWeekdays=[0,1,2,3,4,5,6]">全选</button><button type="button" class="text-button" :disabled="settingsLocked" @click="profileWeekdays=[]">清空</button></div>
        </div>
        <div class="batch-fields">
          <label class="batch-field"><span>批量每日上限</span><DurationInput v-model="profileBatchLimit" :allow-zero="true" :max-minutes="1440" :disabled="settingsLocked" aria-label="批量每日上限" @validity="batchValid=$event" /></label>
          <div class="window-pair"><label>批量时段开始<input type="time" v-model="profileBatchStart" :disabled="settingsLocked"></label><label>批量时段结束<input type="time" v-model="profileBatchEnd" :disabled="settingsLocked"></label></div>
          <button type="button" class="apply-batch" :disabled="settingsLocked || !profileWeekdays.length" @click="applyProfileBatch">应用到所选星期</button>
          <p v-if="profileBatchHint" class="muted small batch-hint" role="status">{{ profileBatchHint }}</p>
        </div>
      </div>
      <div class="weekly-grid profile-grid">
        <div v-for="(windows,index) in profile.windows" :key="index" class="weekly-row profile-row">
          <span class="weekly-label">{{ weekdays[index] }}</span>
          <DurationInput :model-value="limitDrafts[index] ?? null" :allow-zero="true" :max-minutes="1440" :disabled="settingsLocked" :aria-label="`${weekdays[index]}上限`" @update:model-value="setLimit(index, $event)" @validity="limitValidity[index]=$event" />
          <div class="window-pair">
            <div v-for="(window,position) in windows" :key="position" class="window-item">
              <label>开始<input type="time" :value="clock(window.start)" required @input="window.start=minutes($event); changed()"></label>
              <label>结束<input type="time" :value="clock(window.end===1440?0:window.end)" required @input="window.end=minutes($event,true); changed()"></label>
              <button type="button" class="text-button" @click="windows.splice(position,1); changed()">移除</button>
            </div>
          </div>
          <button type="button" class="text-button add-window" :disabled="windows.length>=4" @click="windows.push({start:1140,end:1320}); changed()">＋ 添加时段</button>
        </div>
      </div><p v-if="profileEnabled && pendingLimits.length" class="muted small pending-limits" role="status">{{ pendingLimits.map(index => weekdays[index]).join('、') }}的每日上限待设置：填分钟数，0 表示当天不安排；清空不沿用上次保存的值，也不当作 0。</p>
      <details class="advanced-params"><summary>高级参数（按需展开）</summary><div class="field-grid"><label>繁忙阈值（分钟）<input v-model.number="profile.busy_threshold" type="number" min="1" max="1440" required></label><label>繁忙日上限（分钟）<input v-model.number="profile.light_limit" type="number" min="0" max="1440" required></label><label>前后缓冲（分钟）<input v-model.number="profile.buffer_minutes" type="number" min="0" max="120" required></label><label>最小时间块（分钟）<input v-model.number="profile.minimum_block" type="number" min="1" max="1440" required></label></div><label class="check-label"><input v-model="profile.light_enabled" type="checkbox">启用繁忙日轻量上限</label><p class="muted small">这些参数只影响建议预算的计算方式；不确定就保持默认。</p></details></template></fieldset></form>
    </section>
    <section v-show="settingsStep==='review'" class="time-step" aria-labelledby="time-step-impact-title">
      <div class="section-heading"><h2 id="time-step-impact-title">3 · 影响预览</h2><span class="muted small">{{ dirty ? '有未保存的更改' : '已保存设置' }}</span></div>
      <p class="muted small">这里的“预览保存更改”只保存来源与投入偏好（第 1、2 步）。与“调整安排”里的操作区别：</p>
      <ul class="impact-list">
        <li><strong>保存来源与偏好（本页）</strong>：写入课表来源（含启用 / 停用）与投入偏好；已确认的日期预算、目标和任务一律保持。</li>
        <li><strong>采用日期预算（调整安排）</strong>：把按来源重新计算的每日可用分钟写入日期预算；任务不自动挪动。</li>
        <li><strong>调整计划（调整安排）</strong>：按预览挪动任务日期；任务工作量与目标期限保持。</li>
      </ul>
    <div v-if="!proposal" class="save-actions"><p class="muted small">先核对草案，再确认保存。{{ dirty ? '有未保存更改。' : '没有未保存更改。' }}</p><button class="primary" :disabled="settingsLocked || !dirty" @click="preview">预览保存更改</button></div>
    <section v-if="proposal" class="time-preview" aria-labelledby="time-preview-title"><h2 id="time-preview-title">确认保存来源与投入偏好</h2><p>只保存以下来源与投入偏好；已有净预算和目标计划保持原样。</p><div v-for="item in proposal.options[0]?.impact.sources" :key="item.name" class="preview-row"><strong>{{ item.name }}</strong><span>{{ item.change==='added'?'新增':item.change==='updated'?'更新':'保持' }} · {{ item.enabled?'启用':'停用' }} · {{ item.event_count ? item.event_count + " 项文件日程" : item.active_rule_count + " 条有效规则" }}</span></div><details><summary>核对全部课程与重复规则</summary><div v-for="source in proposal.options[0]?.changes.sources" :key="source.origin_key ?? source.name"><h3>{{ source.name }}</h3><ul><li v-for="rule in source.rules" :key="rule.rule_key">{{ rule.title }} · {{ rule.from_date }} 至 {{ rule.until_date }} · {{ rule.days.map(index=>weekdays[index]).join("、") }} · {{ clock(rule.start) }}–{{ clock(rule.end) }} · {{ rule.interval===2 ? "隔周" : rule.from_date===rule.until_date ? "单次" : "每周" }}{{ rule.active ? "" : " · 非本周，不计占用" }}{{ rule.excluded_dates.length ? " · 排除 "+rule.excluded_dates.join("、") : "" }}</li></ul></div></details><p>{{ proposal.options[0]?.changes.profile ? '保存所列投入偏好（'+proposal.options[0].changes.profile.from_date+' 至 '+proposal.options[0].changes.profile.until_date+'）。' : '不保存个人投入偏好。' }}</p><details v-if="proposal.options[0]?.changes.profile"><summary>核对全部投入设置</summary><ul><li v-for="(windows,index) in proposal.options[0].changes.profile.windows" :key="index">{{ weekdays[index] }}上限 {{ proposal.options[0].changes.profile.limits[index] }} 分钟；窗口 {{ windows.map(window=>clock(window.start)+"–"+clock(window.end)).join("、") || "休息 / 无窗口" }}</li></ul><p>繁忙阈值 {{ proposal.options[0].changes.profile.busy_threshold }} 分钟；轻量上限 {{ proposal.options[0].changes.profile.light_limit }} 分钟；缓冲 {{ proposal.options[0].changes.profile.buffer_minutes }} 分钟；最小时间块 {{ proposal.options[0].changes.profile.minimum_block }} 分钟；轻量档{{ proposal.options[0].changes.profile.light_enabled ? "启用" : "关闭" }}。</p></details><div class="secondary-actions"><button class="primary" :disabled="busy" @click="confirm">确认保存时间设置</button><button :disabled="busy" @click="reject">放弃这次预览</button></div></section>
    </section>
    </div>
    <div v-show="mode==='adjust'" class="schedule-adjustments">
      <div class="schedule-panel-heading"><h2>调整安排</h2><button :disabled="settingsLocked" @click="showSchedule">返回日程</button></div>
    <TimeBudgetPreview :today="today" :selected="selected" :saved-profile="!!stored?.profile" :dirty="dirty" :busy="busy" :blocked="importBusy || importPreview || !!proposal || !!dailyProposal || !!adjustmentProposal || !!recoveryProposal" :proposal="budgetProposal" :stale="budgetStale" @prepare="previewBudget" @confirm="confirmBudget" @reject="rejectBudget" @invalidate="invalidateBudget" />
    <PlanAdjustment :plans="plans" :today="today" :selected="selected" :dirty="dirty" :busy="busy" :blocked="importBusy || importPreview || !!proposal || !!dailyProposal || !!budgetProposal || !!recoveryProposal" :proposal="adjustmentProposal" :stale="adjustmentStale" @prepare="previewAdjustment" @confirm="confirmAdjustment" @reject="rejectAdjustment" @invalidate="invalidateAdjustment" />
    <RecoveryPlan :plans="plans" :today="today" :selected="selected" :dirty="dirty" :busy="busy" :blocked="importBusy || importPreview || !!proposal || !!dailyProposal || !!budgetProposal || !!adjustmentProposal" :diagnosis="recoveryDiagnosis" :diagnosis-stale="diagnosisStale" :proposal="recoveryProposal" :stale="recoveryStale" :source="recoverySource" :source-error="sourceError" :source-review-ids="sourceReviewIds" @diagnose="diagnoseRecovery" @prepare="previewRecovery" @confirm="confirmRecovery" @reject="rejectRecovery" @invalidate="invalidateRecovery" @open-source="openRecoverySource" @close-source="closeRecoverySource" :ai-advice="props.aiAdvice" @ask-ai="emit('askAi', $event)" />
    </div>
  </template>
</template>

<style scoped src="../time-calendar.css"></style>
