<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { api, ApiError, commandSender, newRequestId, startSession, isUnknownOutcome } from './api'
import { reportDesktopClose } from './desktop'
import { IDLE_OPERATION, failedOperation, operationKeepsGuard, runningOperation, type OperationView } from './operation'
import { planLeave, type ChildBlocker, type LeaveContext, type LeavePlan } from './leave'
import { UiDraftClient, sha256Hex, canonicalJson } from './draft/ui-draft-client'
import { applyGoalDraft, exportGoalDraft, goalGroupUnchanged, type GoalDraftPayload, type GoalDraftRequestIdentity } from './draft/goal-draft'
import { timeDraftPort, type TimeDraftSnapshot } from './draft/time-draft-bridge'
import type { CapacityDay, GoalSummary, PlanEdit, Proposal, SavedPlan, TaskDraft } from './api'
import type { RecordDetail } from './record-api'
import TimeBudgetEditor from './components/TimeBudgetEditor.vue'
import TimeSettings from './components/TimeSettings.vue'
import DurationInput from './components/DurationInput.vue'
import AppNavigation from './components/AppNavigation.vue'
import { mergeRecognizedGoal } from './goal-merge'
import OperationStatus from './components/OperationStatus.vue'
import LeaveConfirm from './components/LeaveConfirm.vue'
import GoalLifecycleDialog from './components/GoalLifecycleDialog.vue'
import GoalProgress from './components/GoalProgress.vue'
import QuickGoal from './components/QuickGoal.vue'
import RecordWorkspace from './components/RecordWorkspace.vue'
import SearchWorkspace from './components/SearchWorkspace.vue'
import MilestoneWorkspace from './components/MilestoneWorkspace.vue'
import GoalHistory from './components/GoalHistory.vue'
import MemoryWorkspace from './components/MemoryWorkspace.vue'
import DataMaintenancePanel from './components/DataMaintenancePanel.vue'
import AiSettingsPanel from './components/AiSettingsPanel.vue'
import type { CompensationScope, HistoryDetail, HistoryList, HistoryProposal } from './history-api'
import { recognizeGoal } from './goal-recognition'
import { expandDailyTasks } from './calendar-plan'

const ready = ref(false), busy = ref(false), error = ref(''), notice = ref(''), canRegenerate = ref(false)
const goals = ref<GoalSummary[]>([]), revision = ref(0), selected = ref<SavedPlan | null>(null)
const view = ref<'today' | 'list' | 'time' | 'records' | 'search' | 'memory' | 'data' | 'ai' | 'create' | 'preview' | 'assistant' | 'settings'>('today')
const dataVisited = ref(false), dataDraft = ref(false), dataPreview = ref(false)
const dataReturn = ref<typeof view.value>('today')
const aiVisited = ref(false), aiDraft = ref(false), aiPreview = ref(false)
const aiPanelRef = ref<InstanceType<typeof AiSettingsPanel>>()
const aiReturn = ref<typeof view.value>('today')
type RestoreCompletion = { operation_id: string; revision: number; safety_filename: string; safety_artifact?: { filename: string } }
const restoreCompleted = ref<RestoreCompletion | null>(null)
const memoryVisited = ref(false), memoryDraft = ref(false), memoryPreview = ref(false)
const memorySourceId = ref<string | null>(null), memoryReturn = ref<'today' | 'records'>('today')
const memoryLocked = computed(() => memoryDraft.value || memoryPreview.value)
const recordsVisited = ref(false), recordPreview = ref(false)
const searchVisited = ref(false), searchWorkspace = ref<InstanceType<typeof SearchWorkspace>>()
const recordWorkspace = ref<InstanceType<typeof RecordWorkspace>>()
// Returning to search restores the keyword, group, page and scroll.
const searchReturn = ref(''), searchReturnGroup = ref<'goals' | 'tasks' | 'records'>('goals')
// A task opened from search must stay visible even past the first seven rows.
const locateTaskId = ref('')
const milestonePreview = ref(false), milestoneDraft = ref(false)
const archivedStageGoal = ref<GoalSummary | null>(null)
const archivedHistoryGoal = ref<GoalSummary | null>(null)
interface HistoryState {
  list: HistoryList | null; detail: HistoryDetail | null; proposal: HistoryProposal | null
  detailStale: boolean; stale: boolean; source: RecordDetail | null
  sourceError: string; sourceReviewIds: string[]; error: string; draft: boolean
  savedActionId: string | null
  confirmSender: ReturnType<typeof commandSender>
  confirmAttempt: { path: string; body: { option_id: string; payload_digest: string; expected_revision: number } } | null
}
const historyStates = reactive<Record<string, HistoryState>>({})
function historyFor(goalId: string): HistoryState {
  return historyStates[goalId] ??= { list: null, detail: null, proposal: null,
    detailStale: false, stale: false, source: null, sourceError: '', sourceReviewIds: [],
    error: '', draft: false, savedActionId: null, confirmSender: commandSender(), confirmAttempt: null }
}
const historyGoal = computed(() => showDeleted.value ? archivedHistoryGoal.value : selected.value?.goal ?? null)
const historyState = computed(() => historyGoal.value ? historyFor(historyGoal.value.id) : null)
// The existing writer guards also protect a retained memory draft or preview.
const historyLocked = computed(() => memoryLocked.value || Object.values(historyStates).some(s => s.draft || !!s.proposal))
const historyBlocked = computed(() => timePreview.value || timeDraft.value || recordPreview.value || milestonePreview.value || milestoneDraft.value || !!removalTarget.value)
const historyBindings = computed(() => {
  const goal = historyGoal.value, state = historyState.value
  if (!goal || !state) return null
  return { goal, today, busy: busy.value, blocked: historyBlocked.value || !!state.confirmAttempt,
    list: state.list, detail: state.detail, proposal: state.proposal,
    detailStale: state.detailStale, stale: state.stale,
    source: state.source, sourceError: state.sourceError, sourceReviewIds: state.sourceReviewIds, error: state.error,
    onLoad: loadHistory, onOpen: openHistory, onPrepare: prepareHistory, onConfirm: confirmHistory,
    onReject: rejectHistory, onInvalidate: () => { state.stale = !!state.proposal },
    onOpenSource: openHistorySource, onCloseSource: closeHistorySource,
    onDraft: (value: boolean) => { state.draft = value },
  }
})
const allPlans = ref<SavedPlan[]>([]), sharedDays = ref<CapacityDay[]>([])
const taskDurationValidity = ref<Record<string, boolean>>({})
const taskDurationsValid = computed(() => Object.values(taskDurationValidity.value).every(Boolean))
const timeBudgetValid = ref(false), editingStartOn = ref('')
const timePreview = ref(false), timeDraft = ref(false)
const goalConfirm = ref(false)
const deletedGoals = ref<GoalSummary[]>([]), showDeleted = ref(false)
const goalTabs = ref<HTMLDivElement>()
const removalTarget = ref<{ goal: GoalSummary; action: 'delete' | 'restore'; expectedRevision: number; taskCount?: number; plannedMinutes?: number; plannedDays?: number } | null>(null)
const removalError = ref(''), removalStale = ref(false)
const completedCount = computed(() => selected.value?.tasks.filter(task => task.status==='done').length ?? 0)
const activeTaskCount = computed(() => selected.value?.tasks.filter(task => task.status!=='dropped').length ?? 0)
const proposal = ref<Proposal | null>(null), editing = ref<PlanEdit | null>(null)
const appliedGoalId = ref<string | null>(null)
const send = commandSender()
// Current action area state (U13): running / failed / unknown-outcome with next actions.
const operation = ref<OperationView>(IDLE_OPERATION)
// Request identity of the in-flight or unsettled goal preview request. Kept so a
// timed-out or cancelled wait can be checked with the same Idempotency-Key instead
// of creating a second preview. Restoring it after a restart belongs to the draft.
const pendingGenerate = ref<{ requestId: string; path: string; body: Record<string, unknown>; bodyDigest: string } | null>(null)
// Retries repeat the very same command (same request identity) instead of issuing a new one.
const operationRetry = ref<(() => Promise<void>) | null>(null)
let generateAbort: AbortController | null = null
// 本机草稿（U09）：目标创建表单跨导航/重启可恢复；只存表单与必要的请求/预览身份。
const goalDrafts = new UiDraftClient<GoalDraftPayload>('goal-create')
const draftView = ref(goalDrafts.view())
const draftsActive = ref(false)
let draftTimer: ReturnType<typeof setTimeout> | undefined
// 进入 AI 时的表单快照：旧 AI 结果不得覆盖其后的人工修改。
const aiEntrySnapshot = ref<GoalDraftPayload | null>(null)
const timeSettingsRef = ref<InstanceType<typeof TimeSettings>>()
const timePort = computed(() => timeDraftPort(timeSettingsRef.value))
// 时间草稿的完整接入由根组合验收（B 组 TimeSettings 提供三个接口后生效）。
// 接口未接入时走安全 fallback：不写入、不恢复、不声称已保存。
const timeDrafts = new UiDraftClient<TimeDraftSnapshot>('time-settings')
let timeDraftLoaded = false, restoringTimeDraft = false, resettingTimeDraft = false
let timeDraftTimer: ReturnType<typeof setTimeout> | undefined
const timeDraftFingerprint = ref<string | null>(null)
const timeDraftPersisted = computed(() => {
  const snapshot = timePort.value.exportDraft()
  if (!timePort.value.available) return timeDraftFingerprint.value !== null
  return snapshot !== null && canonicalJson(snapshot) === timeDraftFingerprint.value
})
async function restoreTimeDraftIfPortReady() {
  const port = timePort.value
  if (!port.available || timeDraftLoaded || ['unknown', 'busy'].includes(port.getLeaveState().kind)) return
  timeDraftLoaded = true; restoringTimeDraft = true
  try {
    const snapshot = await timeDrafts.load()
    if (snapshot?.payload) {
      if (port.getLeaveState().kind !== 'clean') { notice.value = '已保存的时间草稿仍在本机，当前输入有变化，未覆盖。'; return }
      const result = await port.restoreDraft(snapshot.payload)
      notice.value = result.message ?? ''
      if (result.status !== 'rejected') timeDraftFingerprint.value = canonicalJson(port.exportDraft())
    }
  } finally { restoringTimeDraft = false }
}
watch(() => [timePort.value.available, timePort.value.getLeaveState().kind], () => { void restoreTimeDraftIfPortReady() })
async function saveTimeDraft(): Promise<boolean> {
  clearTimeout(timeDraftTimer)
  const port = timePort.value, state = port.getLeaveState(), payload = port.exportDraft()
  if (!timeDraftLoaded || !payload || !state.canPersist || state.kind === 'preview') {
    error.value = state.reason; return false
  }
  const fingerprint = canonicalJson(payload)
  const saved = await timeDrafts.save(payload)
  if (!saved || fingerprint !== canonicalJson(port.exportDraft())) {
    error.value = timeDrafts.view().reason || '时间输入又有变化，请保存最新修改后再切换。'; return false
  }
  timeDraftFingerprint.value = fingerprint
  return true
}
watch(() => timePort.value.exportDraft(), snapshot => {
  if (!timeDraftLoaded || restoringTimeDraft || resettingTimeDraft || !snapshot) return
  timeDrafts.markEdit()
  clearTimeout(timeDraftTimer)
  timeDraftTimer = setTimeout(() => { if (timePort.value.exportDraft() && timePort.value.getLeaveState().canPersist) void saveTimeDraft() }, 800)
}, { deep: true, flush: 'sync' })
async function timeSettingsSaved(value: number) {
  revision.value = value
  resettingTimeDraft = true
  clearTimeout(timeDraftTimer)
  const cleared = await timeDrafts.save(null)
  timeDraftFingerprint.value = null
  resettingTimeDraft = false
  if (!cleared) notice.value = '来源与偏好已保存，但旧的本机时间草稿未清空；重开时请核对旧草稿的修订号。'
}

onBeforeUnmount(() => clearTimeout(timeDraftTimer))
const message = ref(''), title = ref(''), criteria = ref('')
const quickMessage = ref(''), createFromQuickGoal = ref(false)
/* 日程页头「新建目标」聚焦页尾的 QuickGoal：只展开/聚焦现有输入，不新增请求逻辑。 */
const quickGoalEntry = ref<{ expand: () => void } | null>(null)
const demoMode = ref(false)
function blankTask(): TaskDraft { return { task_key: 'task-' + crypto.randomUUID(), title: '', estimated_minutes: 30, task_type: 'practice', estimate_source: 'user', priority: 1, depends_on: [], due_on: null } }
const taskCadence = ref<Record<string, 'once' | 'daily'>>({})
const inputTasks = ref<TaskDraft[]>([blankTask()])
function leaveDemo() { if (demoMode.value) { demoMode.value = false; inputTasks.value = [blankTask()]; notice.value = '目标内容已修改，请填写自己的任务；建模示例任务已移除。' } }
function loadDemo() { clearTimeout(recognitionTimer); resetRecognition(); demoMode.value = true; message.value = '我想完成 Blender 头发建模练习，先练习曲线，再做头发，最后检查成果。'; title.value = '完成 Blender 头发建模练习'; criteria.value = '完成练习，并亲自检查曲线、头发形状和练习成果。'; inputTasks.value = []; notice.value = '已明确载入建模演示；修改目标内容会退出演示。' }
function editGoalTitle() { if (editing.value?.tasks.some(task => task.estimate_source === 'mock')) { editing.value.tasks = [blankTask()]; notice.value = '示例目标名称已修改，请填写对应任务；演示任务已移除。' } }
const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date())
function plusDays(value: string, offset: number) {
  return new Date(Date.parse(`${value}T00:00:00Z`) + offset * 86400000).toISOString().slice(0, 10)
}
const startOn = ref(plusDays(today, 1)), deadline = ref(plusDays(today, 3))
// 在线候选只落到本机可编辑草案：goal_plan 进创建页，事实/恢复候选留给对应页面采用。
const pendingAiCandidate = ref<Record<string, unknown> | null>(null)
const aiEntry = ref<import('./ai-api').AiEntry | null>(null)
// 从记录页进入 AI：把这条原文的身份一起带过去，不再让用户在设置里自由选用途。
function openAiForRecord(payload: { id: string; text: string }) {
  aiReturn.value = 'records'
  aiEntry.value = {
    purpose: 'record_facts',
    record_id: payload.id,
    input_text: payload.text,
  }
  aiVisited.value = true
  view.value = 'ai'
}
// 目标创建页入口：带着当前正文进 AI 页，只做 goal_plan，不替用户跳过本地核对。
async function startGoalAssistant() { await openCreate(); if (view.value === 'create') await openAiForGoal() }
async function openAiForGoal() {
  if (!await saveGoalDraft()) return
  aiReturn.value = 'create'
  aiEntry.value = { purpose: 'goal_plan', input_text: message.value }
  // 记录进入 AI 时的表单快照：旧 AI 结果不得覆盖其后的人工修改。
  aiEntrySnapshot.value = exportGoalDraft(currentGoalForm())
  aiVisited.value = true
  view.value = 'ai'
}
function openAiForRecovery(scope: Record<string, unknown>) {
  aiReturn.value = 'time'
  aiEntry.value = { purpose: 'recovery_plan', recovery_scope: scope }
  aiVisited.value = true
  view.value = 'ai'
}
function adoptAiCandidate(candidate: Record<string, unknown>) {
  if (candidate.kind === 'goal_plan') {
    const tasks = Array.isArray(candidate.tasks) ? candidate.tasks as Record<string, unknown>[] : []
    // 采用即填进"新建目标"表单真正绑定的字段，而不是另起一份界面上看不到的草案。
    // 进入 AI 后被人工改过的字段一律保留：旧 AI 结果不能覆盖后来修改。
    const before = aiEntrySnapshot.value
    const current = exportGoalDraft(currentGoalForm())
    const untouched = (group: 'title' | 'criteria' | 'message' | 'tasks') => !before || goalGroupUnchanged(before, current, group)
    const kept: string[] = []
    if (untouched('message')) message.value = String(candidate.summary ?? candidate.description ?? '')
    else kept.push('描述')
    if (untouched('title')) title.value = String(candidate.title ?? '').slice(0, 160)
    else kept.push('目标名称')
    if (untouched('criteria')) criteria.value = String(candidate.success_criteria ?? '')
    else kept.push('完成标准')
    if (untouched('tasks')) {
      inputTasks.value = tasks.map((task, index) => ({
        ...blankTask(),
        task_key: String(task.task_key ?? `ai-task-${index + 1}`),
        title: String(task.title ?? '').slice(0, 160),
        task_type: 'practice',
        estimated_minutes: Number(task.estimated_minutes ?? 30),
        estimate_source: 'ai_candidate' as const,
        priority: Number(task.priority ?? 3),
        depends_on: Array.isArray(task.depends_on) ? task.depends_on.map(String) : [],
      }))
      // 每日节奏走既有映射：daily 在起止日期内逐日展开，不会被丢成一次性任务。
      taskCadence.value = Object.fromEntries(
        tasks.map((task, index) => [
          inputTasks.value[index].task_key,
          task.cadence === 'daily' ? 'daily' : 'once',
        ]),
      )
    } else kept.push('任务')
    demoMode.value = false
    resetRecognition()
    // 已采用的内容按人工确认处理，后续识别不会悄悄改写。
    titleEdited.value = untouched('title') ? true : titleEdited.value
    criteriaEdited.value = untouched('criteria') ? true : criteriaEdited.value
    tasksEdited.value = untouched('tasks') ? true : tasksEdited.value
    view.value = 'create'
    notice.value = '已把候选放进新建目标表单（来源为 AI 候选）；请核对标题、估时、依赖与每日节奏后再保存。'
      + (kept.length ? ` 其中${kept.join('、')}在进入 AI 后被你改过，已保留你的版本，未被候选覆盖。` : '')
    return
  }
  pendingAiCandidate.value = (
    candidate.kind === 'recovery_plan' && aiEntry.value?.recovery_scope
      ? { ...candidate, recovery_scope: aiEntry.value.recovery_scope }
      : candidate
  )
  if (candidate.kind === 'record_facts' && aiEntry.value?.record_id) {
    recordWorkspace.value?.openRecord(aiEntry.value.record_id)
    view.value = 'records'
    notice.value = '已打开对应原文，请在核对表单里逐条采用候选。'
    return
  }
  notice.value = '恢复候选已保留；请打开恢复页，在诊断核对里采用。'
}
const capacity = ref<CapacityDay[]>([])
const recognitionNote = ref(''), titleEdited = ref(false), criteriaEdited = ref(false), tasksEdited = ref(false), datesEdited = ref(false)
let recognitionTimer: ReturnType<typeof setTimeout> | undefined
function resetRecognition() { clearTimeout(recognitionTimer); titleEdited.value=false; criteriaEdited.value=false; tasksEdited.value=false; datesEdited.value=false; recognitionNote.value='' }
function markTitle() { titleEdited.value=true; leaveDemo() }
function applyRecognition() {
  if (demoMode.value) return
  const recognized = recognizeGoal(message.value, today)
  const merged = mergeRecognizedGoal({ recognized, current: { message: message.value, today },
    fields: { title: title.value, successCriteria: criteria.value, startOn: startOn.value, deadline: deadline.value },
    manual: { title: titleEdited.value, successCriteria: criteriaEdited.value, tasks: tasksEdited.value, dates: datesEdited.value } })
  const patch = merged.patch
  if (patch.title !== undefined) title.value = patch.title
  if (patch.successCriteria !== undefined) criteria.value = patch.successCriteria
  if (patch.tasks) {
    inputTasks.value = patch.tasks.map((task,index) => ({ ...blankTask(), task_key:'recognized-'+index, title:task.title, estimated_minutes:task.minutes ?? 0 }))
    taskCadence.value = Object.fromEntries(patch.tasks.map((task,index) => ['recognized-'+index,task.daily?'daily':'once']))
  }
  if (patch.startOn !== undefined) startOn.value = patch.startOn
  if (patch.deadline !== undefined) deadline.value = patch.deadline
  recognitionNote.value = message.value.trim() ? '已补全明确的时间与期限，请核对。'+merged.notes.join(' ') : ''
}
function describe() { leaveDemo(); clearTimeout(recognitionTimer); recognitionTimer=setTimeout(applyRecognition,450) }
onBeforeUnmount(()=>clearTimeout(recognitionTimer))
const currentOption = computed(() => proposal.value?.options[0])
const days = computed(() => [...new Set(currentOption.value?.changes.allocations.map(a => a.local_date) ?? [])])
const previewDayPage = ref(0)
const previewPageDays = computed(() => days.value.slice(previewDayPage.value * 7, previewDayPage.value * 7 + 7))
watch(() => proposal.value?.id, () => { previewDayPage.value = 0 })
const previewTaskGroups = computed(() => {
  const groups = new Map<string, { title: string; count: number; minutes: number; daily: boolean }>()
  for (const task of currentOption.value?.changes.tasks ?? []) {
    const daily = task.task_type === 'daily_practice'
    const key = daily ? JSON.stringify([task.title, task.estimated_minutes]) : task.task_key
    const group = groups.get(key) ?? { title: task.title, count: 0, minutes: 0, daily }
    group.count++; group.minutes += task.estimated_minutes; groups.set(key, group)
  }
  return [...groups.values()]
})
const totalMinutes = computed(() => editing.value?.tasks.reduce((sum, task) => sum + Number(task.estimated_minutes || 0), 0) ?? 0)
const navigationLocked = computed(() => !ready.value || busy.value || dataDraft.value || dataPreview.value || aiDraft.value || aiPreview.value || !!removalTarget.value || timePreview.value || (timeDraft.value && !timeDraftPersisted.value) || recordPreview.value || milestonePreview.value || historyLocked.value || view.value === 'preview' || (view.value === 'create' && draftView.value.status !== 'saved'))
const desktopCloseLocked = computed(() => !restoreCompleted.value && (busy.value || operationKeepsGuard(operation.value) || (navigationLocked.value && (ready.value || !error.value)) || milestoneDraft.value || !!quickMessage.value.trim() || !!recordWorkspace.value?.desktopCloseLocked()))
// 关闭状态上报带未保存内容说明（A4/U04）：原生首次关闭对话框据此解释"在决定什么"。
// 文案只陈述事实（未保存/待确认/结果未知），不把未保存说成已保存。
function desktopCloseDetail(): string {
  const parts: string[] = []
  if (busy.value) parts.push('本机请求正在进行')
  if (operationKeepsGuard(operation.value)) parts.push('有一次结果未知的操作待核对')
  const blocker = currentChildBlocker()
  if (blocker) parts.push(`${blocker.source}未完成`)
  const status = draftView.value.status
  if (status === 'editing') parts.push('目标草稿尚未保存到本机')
  else if (status === 'saving') parts.push('目标草稿正在保存到本机')
  else if (status === 'failed') parts.push('目标草稿未成功保存到本机')
  if (proposal.value) parts.push('1 份计划预览待确认')
  if (quickMessage.value.trim()) parts.push('快捷目标输入未提交')
  return parts.join('；')
}
watch(() => [desktopCloseLocked.value, desktopCloseDetail()] as const, ([locked]) => {
  reportDesktopClose(locked, locked ? desktopCloseDetail() : '').catch(() => { notice.value = '窗口关闭保护连接失败，当前输入仍保留；请先完成或退出编辑。' })
}, { immediate: true, flush: 'sync' })
function protectDesktopUnload(event: BeforeUnloadEvent) {
  if (!window.__PGO_DESKTOP_CLOSE__ || !desktopCloseLocked.value) return
  event.preventDefault(); event.returnValue = ''
}
function protectDesktopReload(event: KeyboardEvent) {
  if (!window.__PGO_DESKTOP_CLOSE__ || !desktopCloseLocked.value) return
  if (event.key === 'F5' || ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'r')) {
    event.preventDefault(); notice.value = '当前输入已保留，请先完成或退出编辑，再刷新。'
  }
}
onMounted(() => { window.addEventListener('beforeunload', protectDesktopUnload); window.addEventListener('keydown', protectDesktopReload, true) })
onBeforeUnmount(() => { window.removeEventListener('beforeunload', protectDesktopUnload); window.removeEventListener('keydown', protectDesktopReload, true) })
// ---- 导航离开流程（U07）：解释原因、保留草稿或明确放弃，不再整片禁用导航 ----
const leaveDialogPlan = ref<LeavePlan | null>(null)
const pendingLeaveAction = ref<{ label: string; run: () => void } | null>(null)
function currentChildBlocker(): ChildBlocker | null {
  if (milestoneDraft.value || milestonePreview.value) return { source: '里程碑编辑', reason: '里程碑的定义、佐证或复盘仍在编辑/待确认。', view: 'today' }
  if (historyLocked.value) return { source: '计划历史编辑', reason: '计划历史里还有未确认的调整或补偿预览。', view: 'list' }
  // 恢复计划编辑发生在 TimeSettings 内部，通过 draft/preview 事件上抛为 timeDraft/timePreview，
  // 由下面"时间与课表"分支一并拦截（App 层没有独立的 recovery 状态）。
  if (aiDraft.value || aiPreview.value) return { source: 'AI 设置输入', reason: 'AI 设置里还有未发送或待核对的输入。', view: 'ai' }
  if (recordPreview.value || recordWorkspace.value?.desktopCloseLocked()) return { source: '成长记录编辑', reason: '成长记录还有未提交的输入或预览。', view: 'records' }
  if (dataDraft.value || dataPreview.value) return { source: '数据维护', reason: '数据维护里还有未确认的恢复预览。', view: 'data' }
  if ((timeDraft.value && !timeDraftPersisted.value) || timePreview.value) return {
    source: '时间与课表',
    reason: timePreview.value ? '当前页面有尚未确认的预览。请先确认保存，或使用页面里的取消/放弃预览返回编辑。' : timePort.value.getLeaveState().reason,
    view: 'time',
  }
  return null
}
function leaveContext(): LeaveContext {
  const blocker = currentChildBlocker()
  return {
    busy: busy.value,
    operationUnknown: operationKeepsGuard(operation.value) || !!pendingGenerate.value,
    draftStatus: draftView.value.status,
    draftHasContent: draftView.value.hasContent,
    hasPendingProposal: !!proposal.value,
    childBlocker: blocker,
    childViewActive: !!blocker && (blocker.view === view.value || blocker.view === 'time' && (view.value === 'today' || view.value === 'time')),
    timeDraftPersistable: timePort.value.available && timePort.value.getLeaveState().canPersist && !timePreview.value,
  }
}
const leaveBanner = computed(() => planLeave(leaveContext()).banner)
function guardLeave(label: string, run: () => void) {
  const plan = planLeave(leaveContext())
  if (plan.canSwitchNow) { run(); return }
  pendingLeaveAction.value = { label, run }
  leaveDialogPlan.value = plan
}
const NAVIGATION_LABELS: Record<string, string> = { today: '日程', list: '我的目标', time: '时间与课表', records: '成长记录', search: '搜索', ai: 'AI 助手' }
function requestNavigate(target: 'today' | 'list' | 'time' | 'records' | 'search' | 'ai') {
  if (target === 'ai') { guardLeave('AI 助手', () => { view.value = 'assistant' }); return }
  guardLeave(NAVIGATION_LABELS[target] ?? target, () => navigate(target))
}
function requestCreate(seed = '') { guardLeave('新建目标', () => openCreate(seed)) }

async function resolveLeave(choice: string) {
  const run = pendingLeaveAction.value?.run
  const close = () => { leaveDialogPlan.value = null; pendingLeaveAction.value = null }
  if (choice === 'stay') { close(); return }
  if (choice === 'check-result') { close(); await handleOperationAction('recheck'); return }
  if (choice === 'handle-preview') { close(); if (proposal.value) view.value = 'preview'; return }
  if (choice === 'discard-preview') {
    // 明确放弃预览走既有 reject 命令（业务确认/版本保护不变），不是绕过确认写入。
    close(); if (proposal.value) await reject(); return
  }
  if (choice === 'handle-child') {
    const blocker = currentChildBlocker(); close()
    if (blocker) view.value = blocker.view as typeof view.value
    return
  }
  if (choice === 'keep-time-draft' && !await saveTimeDraft()) return
  if (choice === 'keep-draft' && !await saveGoalDraft()) return
  if (choice === 'discard-draft' && !await discardGoalDraft()) return
  if (choice === 'keep-and-switch' && pendingGenerate.value && !await saveGoalDraft()) return
  if (choice === 'stop-wait-and-switch') { generateAbort?.abort(); if (!await saveGoalDraft()) return }
  close()
  run?.()
}
const activeNavigation = computed(() => view.value === 'assistant' ? 'ai' : view.value === 'settings' || view.value === 'data' ? 'settings' : view.value === 'ai' ? (!aiEntry.value ? 'settings' : aiEntry.value.purpose==='goal_plan' && ['list','create'].includes(aiReturn.value) ? 'list' : 'ai') : view.value === 'memory' ? memoryReturn.value : view.value === 'today' || view.value === 'time' ? 'today' : view.value === 'records' ? 'records' : view.value === 'search' ? 'search' : 'list')
// 真正的视图切换。离开保护由 guardLeave/requestNavigate 负责（解释 + 明确选择），
// 这里不再无声拒绝，否则导航按钮看起来像坏掉（U07）。
function navigate(target: 'today' | 'list' | 'time' | 'records' | 'search') {
  if (target === 'records') recordsVisited.value = true
  if (target === 'search') searchVisited.value = true
  view.value = target === 'time' ? 'today' : target
  error.value = ''; notice.value = ''
}
function openDataMaintenance() {
  if (restoreCompleted.value) return
  dataReturn.value = view.value === 'data' ? 'today' : view.value
  dataVisited.value = true; view.value = 'data'; error.value = ''; notice.value = ''
}
async function backFromDataMaintenance() {
  await nextTick()
  if (busy.value || dataDraft.value || dataPreview.value) {
    notice.value = '请先查明这次恢复结果，或明确放弃尚未确认的恢复预览。'; return
  }
  view.value = dataReturn.value
}
function openAiSettings() {
  if (restoreCompleted.value) return
  aiEntry.value = null
  aiReturn.value = view.value === 'ai' ? aiReturn.value : view.value
  aiVisited.value = true; view.value = 'ai'; error.value = ''; notice.value = ''
}
function openGoalPlanning() {
  aiReturn.value = 'list'
  aiEntry.value = { purpose: 'goal_plan', input_text: '' }
  aiEntrySnapshot.value = exportGoalDraft(currentGoalForm())
  aiVisited.value = true; view.value = 'ai'; error.value = ''; notice.value = ''
}
async function backFromAiSettings() {
  await nextTick()
  if (busy.value || aiDraft.value || aiPreview.value) {
    notice.value = '请先查明这次设置结果，或明确放弃尚未发送的核对草稿。'; return
  }
  view.value = aiReturn.value
}
function finishRestore(result: RestoreCompletion) {
  // Unmount the entire old business tree, including KeepAlive and retained drafts.
  restoreCompleted.value = result; revision.value = result.revision
  ready.value = false; busy.value = false; error.value = ''; notice.value = ''
  dataDraft.value = false; dataPreview.value = false
  aiDraft.value = false; aiPreview.value = false
}
function openMemory(recordId: string | null = null) {
  if (memoryLocked.value) return
  memoryReturn.value = view.value === 'records' ? 'records' : 'today'
  memorySourceId.value = recordId; memoryVisited.value = true; view.value = 'memory'
  error.value = ''; notice.value = ''
}
async function backFromMemory() {
  await nextTick()
  if (busy.value || memoryLocked.value) { notice.value = '请先完成或明确放弃当前记忆草稿、预览。'; return }
  view.value = memoryReturn.value
}

function reload() { window.location.reload() }
function showError(cause: unknown) {
  if (cause instanceof ApiError) {
    error.value = cause.message
    canRegenerate.value = ['REVISION_CONFLICT', 'PROPOSAL_EXPIRED', 'PROPOSAL_NOT_PENDING'].includes(cause.code)
    if (cause.code === 'INSUFFICIENT_CAPACITY') error.value += ` 还缺 ${cause.details.deficit_minutes} 分钟。`
    if (cause.code === 'DAILY_CAPACITY_CONFLICT') {
      const conflicts = cause.details.days as { local_date: string; deficit_minutes: number | null }[]
      error.value += conflicts.map(day => `${day.local_date}：${day.deficit_minutes === null ? '待补时间预算' : '缺 ' + day.deficit_minutes + ' 分钟'}`).join('；')
    }
  } else error.value = cause instanceof Error ? cause.message : '未能连接本地服务。输入已保留，可以重试同一操作。'
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''; canRegenerate.value = false
  try { await action() } catch (cause) { showError(cause) } finally { busy.value = false }
}
async function refresh() {
  const result = await api<{ items: GoalSummary[]; revision: number }>('/api/goals')
  const [stored, plans, deleted] = await Promise.all([
    api<{ items: CapacityDay[]; revision: number }>('/api/availability'),
    Promise.all(result.items.map(goal => api<SavedPlan>(`/api/goals/${goal.id}/plan`))),
    api<{ items: GoalSummary[]; revision: number }>('/api/goals?deleted=true'),
  ])
  if (stored.revision !== result.revision || deleted.revision !== result.revision || plans.some(plan => plan.revision !== result.revision)) {
    throw new ApiError('REVISION_CONFLICT', '数据刚刚发生变化，请刷新后查看。')
  }
  goals.value = result.items; deletedGoals.value = deleted.items; revision.value = result.revision
  sharedDays.value = stored.items; allPlans.value = plans
  if (selected.value) selected.value = plans.find(plan => plan.goal.id === selected.value!.goal.id) ?? null
  if (archivedHistoryGoal.value) archivedHistoryGoal.value = deleted.items.find(g => g.id === archivedHistoryGoal.value!.id) ?? null
  for (const state of Object.values(historyStates)) {
    if (state.detail && state.detail.revision !== result.revision) { state.detailStale = true; state.stale = true }
  }
}
async function syncProgress(value: number) { revision.value = value; await refresh() }
async function updateTask(taskId: string, status: 'done' | 'todo') {
  await run(async () => {
    const result = await send<{ revision: number }>(`/api/tasks/${taskId}/status`, { status, expected_revision: revision.value })
    revision.value = result.revision
    for (const plan of allPlans.value) for (const task of plan.tasks) if (task.id === taskId) task.status = status
    if (selected.value) for (const task of selected.value.tasks) if (task.id===taskId) task.status=status
    notice.value = status==='done' ? '整项任务已标记完成，原计划用时保持不变。' : '任务已恢复为待完成。'
    try { await refresh() } catch { notice.value += ' 已保存，但刷新失败，请重新打开页面。' }
  })
}
async function updateGoal(status: 'completed' | 'active') {
  await run(async () => {
    const result = await send<{ revision: number }>(`/api/goals/${selected.value!.goal.id}/status`, { status, expected_revision: revision.value })
    revision.value=result.revision; selected.value!.goal.status=status; goalConfirm.value=false
    notice.value=status==='completed' ? '你已确认目标达成。原计划和任务状态保留。' : '目标已重新打开，已完成任务保持原状态。'
    try { await refresh() } catch { notice.value += ' 已保存，但刷新失败，请重新打开页面。' }
  })
}
async function openCreate(seed = '') {
  if (draftsActive.value) { view.value = 'create'; return }
  if (milestoneDraft.value || milestonePreview.value || historyLocked.value) { notice.value='当前输入已保留，请先完成或退出编辑。'; return }
  await run(async () => {
    await refresh()
    draftsActive.value = false
    message.value = seed; title.value = ''; criteria.value = ''; demoMode.value = false; inputTasks.value = [blankTask()]; taskCadence.value = {}; resetRecognition()
    createFromQuickGoal.value = !!seed
    startOn.value = today
    capacity.value = sharedDays.value.filter(day => day.local_date >= startOn.value && day.local_date <= plusDays(startOn.value, 2)).map(day => ({...day}))
    deadline.value = plusDays(startOn.value, 2)
    proposal.value = null; selected.value = null; appliedGoalId.value = null
    // 本机草稿优先于空表单：恢复的是用户自己的输入，不会被识别或种子覆盖。
    await restoreGoalDraft()
    if (seed && !message.value) message.value = seed
    if (seed) applyRecognition()
    view.value = 'create'
    draftsActive.value = true
  })
}
function beginRemoval(action: 'delete' | 'restore', goal: GoalSummary) {
  if (busy.value || historyLocked.value) return
  const plan = selected.value?.goal.id === goal.id ? selected.value : null
  removalError.value = ''; removalStale.value = false; goalConfirm.value = false
  removalTarget.value = { goal: { ...goal }, action, expectedRevision: revision.value,
    taskCount: plan?.tasks.filter(task => task.status !== 'dropped').length,
    plannedMinutes: plan?.current_plan.snapshot.allocations.reduce((sum, item) => sum + item.planned_minutes, 0),
    plannedDays: plan ? new Set(plan.current_plan.snapshot.allocations.map(item => item.local_date)).size : undefined }
}
function closeRemoval() { if (!busy.value) removalTarget.value = null }
function removalFailed(cause: unknown) {
  showError(cause); removalError.value = error.value; error.value = ''; canRegenerate.value = false
  removalStale.value = cause instanceof ApiError && ['REVISION_CONFLICT', 'GOAL_ALREADY_DELETED', 'GOAL_NOT_DELETED', 'NOT_FOUND'].includes(cause.code)
}
async function reloadRemoval() {
  await run(async () => {
    try { await refresh(); removalTarget.value = null; notice.value = '已重新读取目标。请再次选择并核对操作。' }
    catch (cause) { removalFailed(cause) }
  })
}
async function confirmRemoval() {
  const target = removalTarget.value
  if (!target || removalStale.value) return
  await run(async () => {
    removalError.value = ''
    try {
      const result = await send<{ revision: number; status: string; conflict_dates?: string[] }>(`/api/goals/${target.goal.id}/${target.action}`, { expected_revision: target.expectedRevision })
      revision.value = result.revision
      if (target.action === 'delete') {
        goals.value = goals.value.filter(goal => goal.id !== target.goal.id)
        allPlans.value = allPlans.value.filter(plan => plan.goal.id !== target.goal.id)
        deletedGoals.value = [...deletedGoals.value.filter(goal => goal.id !== target.goal.id), { ...target.goal, status: result.status }]
        if (selected.value?.goal.id === target.goal.id) selected.value = null
        showDeleted.value = false
        notice.value = '目标已删除，可从“已删除”恢复。'
      } else {
        deletedGoals.value = deletedGoals.value.filter(goal => goal.id !== target.goal.id)
        goals.value = [...goals.value.filter(goal => goal.id !== target.goal.id), { ...target.goal, status: result.status }]
        notice.value = result.conflict_dates?.length ? `目标已恢复，${result.conflict_dates.length} 天存在时间冲突，请到日程核对。` : '目标与原任务已恢复，请到日程核对原日期。'
      }
      removalTarget.value = null
      try { await refresh() } catch { notice.value += ' 已保存，但读取失败，请重新打开页面。' }
      await nextTick(); goalTabs.value?.querySelector<HTMLButtonElement>('button')?.focus()
    } catch (cause) { removalFailed(cause) }
  })
}
async function regenerate() {
  await run(async () => {
    const changes = editing.value ?? currentOption.value?.changes
    if (!changes) { await refresh(); notice.value = '已刷新本地数据。'; return }
    if (changes) {
      message.value = changes.goal.description; title.value = changes.goal.title
      criteria.value = changes.goal.success_criteria; deadline.value = changes.goal.deadline
      capacity.value = JSON.parse(JSON.stringify(changes.availability_days))
      demoMode.value = false; inputTasks.value = JSON.parse(JSON.stringify(changes.tasks))
      startOn.value = capacity.value[0]!.local_date
    }
    await refresh(); proposal.value = null; editing.value = null; view.value = 'create'
    notice.value = '已刷新数据，请检查条件后重新生成预览。'
  })
}
function buildProposalBody(): Record<string, unknown> {
  return {
    message: message.value,
    inputs: {
      title: title.value, deadline: deadline.value, timezone: 'Asia/Shanghai', success_criteria: criteria.value,
      availability_days: capacity.value,
      tasks: demoMode.value ? [] : expandDailyTasks(inputTasks.value, taskCadence.value, startOn.value, deadline.value),
    },
    expected_revision: revision.value,
    mock_scenario_id: demoMode.value ? 'blender-first-loop' : '',
  }
}
function settleOperation() { if (!pendingGenerate.value) operation.value = IDLE_OPERATION }
// The preview request keeps one request identity until its outcome is known. A
// timed-out or cancelled wait therefore re-checks the same Idempotency-Key with
// the same body instead of creating a second preview or a second goal.
async function runGenerate(body: Record<string, unknown>, requestId: string) {
  busy.value = true; error.value = ''; notice.value = ''; canRegenerate.value = false
  operation.value = runningOperation('生成计划预览')
  generateAbort = new AbortController()
  let dispatched = false
  try {
    const frozen = JSON.parse(JSON.stringify(body)) as Record<string, unknown>
    pendingGenerate.value = { requestId, path: '/api/goal-proposals', body: frozen, bodyDigest: await sha256Hex(canonicalJson(frozen)) }
    goalDrafts.markEdit()
    if (!await saveGoalDraft()) throw new ApiError('LOCAL_INPUT', '请求未发出：请先成功保存当前草稿和核对身份。')
    dispatched = true
    const result = await api<{ proposal: Proposal; revision: number }>('/api/goal-proposals', frozen, requestId, { signal: generateAbort.signal })
    if (!result?.proposal || !Array.isArray(result.proposal.options) || !Number.isInteger(result.revision)) {
      throw new ApiError('REQUEST_OUTCOME_UNKNOWN', '响应缺少完整的计划结果，请核对同一次请求。')
    }
    const original = pendingGenerate.value
    pendingGenerate.value = null
    goalDrafts.markEdit()
    if (!await saveGoalDraft()) {
      pendingGenerate.value = original
      throw new ApiError('REQUEST_OUTCOME_UNKNOWN', '已收到预览，但本机尚未保存核对状态，请使用原请求再核对。')
    }
    for (const option of result.proposal.options) {
      const dailyDates = new Map(option.changes.tasks.filter(task => task.task_type === 'daily_practice').map(task => [task.task_key, task.due_on]))
      if (option.changes.allocations.some(item => dailyDates.has(item.task_key) && dailyDates.get(item.task_key) !== item.local_date)) {
        throw new ApiError('SERVICE_UPDATE_REQUIRED', '当前后端服务尚未载入每日练习的更新。请在方便时重新启动开发服务，再生成每日计划预览。')
      }
    }
    proposal.value = result.proposal
    if (proposal.value.state === 'needs_input') {
      operation.value = failedOperation('生成计划预览',
        new ApiError('NEEDS_INPUT', '请补齐目标、期限、成功条件、自己的任务和可用时间。'),
        { retry: '重新生成预览', edit: '返回补齐内容' })
      return
    }
    revision.value = result.revision; editing.value = null; view.value = 'preview'
    settleOperation()
  } catch (cause) {
    if (!dispatched || !isUnknownOutcome(cause)) pendingGenerate.value = null
    operation.value = failedOperation('生成计划预览', cause, { retry: '重新生成预览', edit: '返回修改' })
  } finally {
    busy.value = false; generateAbort = null
  }
}
async function generate() {
  if (busy.value) return
  if (pendingGenerate.value) { await runGenerate(pendingGenerate.value.body, pendingGenerate.value.requestId); return }
  operationRetry.value = generate
  let body: Record<string, unknown>
  try {
    if (!timeBudgetValid.value || !taskDurationsValid.value) throw new ApiError('LOCAL_INPUT', '请先检查日期范围与每周时间。')
    body = buildProposalBody()
  } catch (cause) {
    operation.value = failedOperation('生成计划预览', cause, { retry: '重新生成预览', edit: '返回修改' })
    return
  }
  await runGenerate(body, newRequestId())
}
async function handleOperationAction(id: string) {
  if (id === 'cancel-wait') {
    // Only stops waiting locally. The local service is not cancelled and the
    // business write is not undone: the outcome stays unknown and checkable.
    generateAbort?.abort()
    return
  }
  if (id === 'edit-input') {
    // Keep the request identity: the outcome is still unknown until checked.
    if (!pendingGenerate.value) operation.value = IDLE_OPERATION
    if (view.value === 'preview') { editing.value = null; view.value = 'create' }
    return
  }
  if (id === 'dismiss') { if (!pendingGenerate.value) operation.value = IDLE_OPERATION; return }
  if (id === 'recheck' && pendingGenerate.value) {
    const pending = pendingGenerate.value
    await runGenerate(pending.body, pending.requestId)
    return
  }
  if (id === 'recheck' && !pendingGenerate.value && !operationRetry.value) {
    operation.value = failedOperation('核对生成结果', new ApiError('LOCAL_INPUT', '当前没有保留的请求身份可供核对。'), { retry: '重新生成预览', edit: '返回修改' })
    return
  }
  // 'retry', 'reload-service', or a recheck whose flow keeps its identity inside
  // the command sender: repeating the same command is the identity-safe check.
  await (operationRetry.value ?? generate)()
}
// ---- 本机草稿（U09）：目标创建表单的保存、恢复与放弃 ----
function currentGoalForm() {
  return {
    message: message.value, title: title.value, criteria: criteria.value,
    startOn: startOn.value, deadline: deadline.value, demoMode: demoMode.value,
    tasks: inputTasks.value.map(task => ({
      task_key: task.task_key, title: task.title, estimated_minutes: task.estimated_minutes,
      cadence: (taskCadence.value[task.task_key] ?? 'once') as 'once' | 'daily',
      task_type: task.task_type, estimate_source: task.estimate_source,
      priority: task.priority, depends_on: [...task.depends_on], due_on: task.due_on,
    })),
    capacity: capacity.value.map(day => ({ ...day })),
    requestIdentity: (pendingGenerate.value
      ? { request_id: pendingGenerate.value.requestId, path: pendingGenerate.value.path, body_digest: pendingGenerate.value.bodyDigest, proposal_id: null, body: pendingGenerate.value.body }
      : null) as GoalDraftRequestIdentity | null,
  }
}
async function saveGoalDraft(): Promise<boolean> {
  if (!draftsActive.value) return false
  clearTimeout(draftTimer)
  const payload = exportGoalDraft(currentGoalForm())
  const fingerprint = canonicalJson(payload)
  const result = goalDrafts.save(payload)
  draftView.value = { ...goalDrafts.view(), status: 'saving', label: '正在保存草稿…' }
  const saved = await result
  draftView.value = goalDrafts.view()
  const latest = fingerprint === canonicalJson(exportGoalDraft(currentGoalForm()))
  if (!saved || !latest) {
    error.value = draftView.value.reason || '保存期间输入又有变化，请保存最后的修改后再切换。'
    return false
  }
  return true
}
function scheduleDraftSave() {
  if (!draftsActive.value) return
  goalDrafts.markEdit(); draftView.value = goalDrafts.view()
  clearTimeout(draftTimer)
  draftTimer = setTimeout(() => { void saveGoalDraft() }, 800)
}
watch([message, title, criteria, inputTasks, taskCadence, startOn, deadline, capacity, demoMode], scheduleDraftSave, { deep: true, flush: 'sync' })
onBeforeUnmount(() => clearTimeout(draftTimer))
async function restoreGoalDraft() {
  const snapshot = await goalDrafts.load()
  draftView.value = goalDrafts.view()
  if (!snapshot?.payload) return
  const restored = applyGoalDraft(snapshot.payload)
  message.value = restored.message; title.value = restored.title; criteria.value = restored.criteria
  startOn.value = restored.startOn || startOn.value
  deadline.value = restored.deadline || deadline.value
  demoMode.value = restored.demoMode
  inputTasks.value = restored.tasks.length
    ? restored.tasks.map(task => ({ ...blankTask(), ...task, depends_on: [...task.depends_on] }))
    : [blankTask()]
  taskCadence.value = Object.fromEntries(restored.tasks.map(task => [task.task_key, task.cadence]))
  if (restored.capacity.length) capacity.value = restored.capacity.map(day => ({ ...day }))
  // 恢复的内容视为人工输入：不被后续识别自动覆盖。
  resetRecognition()
  titleEdited.value = !!restored.title
  criteriaEdited.value = !!restored.criteria
  tasksEdited.value = restored.tasks.length > 0
  datesEdited.value = !!(restored.startOn || restored.deadline)
  const identity = snapshot.payload.request_identity
  if (identity) {
    if (identity.body && identity.path === '/api/goal-proposals' && await sha256Hex(canonicalJson(identity.body)) === identity.body_digest) {
      pendingGenerate.value = { requestId: identity.request_id, path: identity.path, body: identity.body, bodyDigest: identity.body_digest }
      operation.value = failedOperation('恢复的生成请求', new ApiError('REQUEST_OUTCOME_UNKNOWN', '已恢复原请求及原始内容，请先核对这次结果。'))
    } else {
      operation.value = failedOperation('恢复的生成请求', new ApiError('REQUEST_OUTCOME_UNKNOWN', '旧草稿缺少原始请求内容，暂不能安全重发。请保留草稿并核对已有预览。'))
    }
  }
  if (!notice.value) notice.value = '已恢复本机草稿（描述、标题、标准、任务、频率、时长、日期）。请核对后再生成。'
}
async function discardGoalDraft(): Promise<boolean> {
  if (busy.value || pendingGenerate.value || operation.value.phase === 'unknown') { error.value = '请先核对原请求结果，再放弃草稿。'; return false }
  clearTimeout(draftTimer)
  const cleared = await goalDrafts.save(null)
  draftView.value = goalDrafts.view()
  if (!cleared) { error.value = draftView.value.reason || '草稿未清空，当前输入已保留。'; return false }
  draftsActive.value = false
  message.value = ''; title.value = ''; criteria.value = ''; demoMode.value = false
  inputTasks.value = [blankTask()]; taskCadence.value = {}
  startOn.value = today; deadline.value = plusDays(today, 2)
  capacity.value = sharedDays.value.filter(day => day.local_date >= startOn.value && day.local_date <= plusDays(startOn.value, 2)).map(day => ({...day}))
  proposal.value = null; pendingGenerate.value = null; operation.value = IDLE_OPERATION
  resetRecognition()
  notice.value = '已放弃本机草稿，表单已清空。正式保存的目标不受影响。'
  await nextTick()
  draftsActive.value = true
  return true
}
function beginEdit() {
  const changes = currentOption.value!.changes
  editingStartOn.value = changes.availability_days[0]!.local_date
  editing.value = JSON.parse(JSON.stringify({ goal: changes.goal, tasks: changes.tasks, availability_days: changes.availability_days }))
}
async function runForm(label: string, action: () => Promise<void>, labels: { retry?: string; edit?: string } = {}) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''; canRegenerate.value = false
  operation.value = runningOperation(label)
  try { await action(); settleOperation() }
  catch (cause) { operation.value = failedOperation(label, cause, labels) }
  finally { busy.value = false }
}
async function saveEdit() {
  if (busy.value) return
  operationRetry.value = saveEdit
  let body: { options: PlanEdit[]; expected_revision: number }
  try {
    if (!timeBudgetValid.value || !taskDurationsValid.value) throw new ApiError('LOCAL_INPUT', '请先检查日期范围与每周时间。')
    body = { options: [editing.value!], expected_revision: proposal.value!.base_revision }
  } catch (cause) {
    operation.value = failedOperation('重新检查计划', cause, { retry: '重新检查并预览', edit: '继续修改' })
    return
  }
  await runForm('重新检查计划', async () => {
    const result = await send<{ proposal: Proposal; revision: number }>(`/api/proposals/${proposal.value!.id}/replace`, body)
    proposal.value = result.proposal; editing.value = null
    notice.value = '已重新检查安排，请确认修改后的内容。'
  }, { retry: '重新检查并预览', edit: '继续修改' })
}
async function confirm() {
  // Retrying a failed confirm reuses the same commandSender identity, so a
  // result that was written but never read back cannot create a second goal.
  operationRetry.value = confirm
  await runForm('确认并保存', async () => {
    if (!appliedGoalId.value) {
      const result = await send<{ goal_id: string; revision: number }>(`/api/proposals/${proposal.value!.id}/confirm`, {
        option_id: currentOption.value!.option_id, payload_digest: currentOption.value!.payload_digest, expected_revision: proposal.value!.base_revision,
      })
      appliedGoalId.value = result.goal_id
    }
    await refresh()
    selected.value = await api<SavedPlan>(`/api/goals/${appliedGoalId.value}/plan`)
    if (createFromQuickGoal.value) quickMessage.value = ''
    createFromQuickGoal.value = false
    // 正式保存成功 → 本机草稿逻辑清空（不物理删除文件）。失败则保留草稿不虚报。
    draftsActive.value = false
    await goalDrafts.save(null)
    draftView.value = goalDrafts.view()
    view.value = 'list'; proposal.value = null; appliedGoalId.value = null
    notice.value = '目标与计划已保存在本机。关闭页面或重启服务后仍可查看。'
  }, { retry: '重试确认（同一请求身份）', edit: '返回预览' })
}
async function reject() {
  operationRetry.value = reject
  await runForm('放弃预览', async () => {
    await send(`/api/proposals/${proposal.value!.id}/reject`)
    view.value = 'list'; proposal.value = null; editing.value = null
    await refresh(); notice.value = '已放弃这个预览，目标列表没有新增。'
  }, { retry: '重试放弃', edit: '返回预览' })
}
// Read-only selection without a busy wrapper, so callers that already run
// inside `run` do not nest and silently skip the selection.
async function selectGoal(goal: GoalSummary) {
  goalConfirm.value = false; showDeleted.value = false
  selected.value = await api<SavedPlan>(`/api/goals/${goal.id}/plan`)
  revision.value = selected.value.revision
}
async function openGoal(goal: GoalSummary) {
  if (milestoneDraft.value || milestonePreview.value || historyLocked.value) return
  await run(async () => { locateTaskId.value=''; await selectGoal(goal) })
}
function taskTitle(key: string) { return currentOption.value?.changes.tasks.find(task => task.task_key === key)?.title ?? key }
// Search jumps reuse the existing goal/record workspaces and remember the
// keyword, group and scroll so the user can return to the same result page.
function rememberSearch() {
  searchWorkspace.value?.rememberScroll()
}
// Jumping to a goal re-reads the source first and verifies it is still visible.
// A new entry point must not bypass the existing stage-draft guards: if a
// milestone draft or preview is open, keep it and stay in search.
function milestoneBlocksJump() {
  if (milestoneDraft.value || milestonePreview.value || historyLocked.value) {
    notice.value = '当前输入已保留，请先完成或退出编辑，再打开搜索结果。'
    return true
  }
  return false
}
async function openSearchGoal(term: string, goalId: string) {
  searchReturn.value = term; searchReturnGroup.value = 'goals'; rememberSearch()
  if (milestoneBlocksJump()) { view.value = 'search'; return }
  await run(async () => {
    await refresh()
    const goal = goals.value.find(item => item.id === goalId)
    if (!goal) { view.value = 'search'; searchWorkspace.value?.markStale(); return }
    locateTaskId.value = ''; await selectGoal(goal); view.value = 'list'
  })
}
// A task jump must also confirm the task still exists and is not dropped.
async function openSearchTask(term: string, goalId: string, taskId: string) {
  searchReturn.value = term; searchReturnGroup.value = 'tasks'; rememberSearch()
  if (milestoneBlocksJump()) { view.value = 'search'; return }
  await run(async () => {
    await refresh()
    const goal = goals.value.find(item => item.id === goalId)
    const plan = goal ? await api<SavedPlan>(`/api/goals/${goal.id}/plan`) : null
    const task = plan ? plan.tasks.find(item => item.id === taskId && item.status !== 'dropped') : undefined
    if (!plan || !task) { view.value = 'search'; searchWorkspace.value?.markStale(); return }
    locateTaskId.value = taskId
    goalConfirm.value = false; showDeleted.value = false
    selected.value = plan; revision.value = plan.revision
    view.value = 'list'
  })
}
// A record jump re-reads the current source before opening it. The detail API
// also returns 200 for a superseded raw text, so existence alone is not enough:
// a superseded version, or a record whose current confirmed fact points at a
// deleted/archived goal, must stay in search instead of opening as the current
// result. A network failure is reported as a failure, never as "source changed".
async function openSearchRecord(term: string, recordId: string) {
  searchReturn.value = term; searchReturnGroup.value = 'records'; rememberSearch()
  await run(async () => {
    await refresh()
    let detail: RecordDetail
    try {
      detail = await api<RecordDetail>(`/api/records/${recordId}`)
    } catch {
      // The source could not be read at all — say so, and do not claim the
      // source changed. The search page keeps its current, visible result.
      view.value = 'search'; searchWorkspace.value?.markStale('unreadable'); return
    }
    const record = detail.record
    const goalId = record.confirmed_fact ? record.confirmed_fact.goal_id : record.goal_id
    const goalVisible = !goalId || goals.value.some(item => item.id === goalId)
    if (record.superseded_by_id || !goalVisible) {
      // This is a historical or detached source, not the current result.
      view.value = 'search'; searchWorkspace.value?.markStale('superseded'); return
    }
    // Mount and activate the records workspace first, then await the jump. Its
    // active reload and the jump share one busy guard; openRecord waits for the
    // reload to settle, so the jump is performed instead of being dropped.
    recordsVisited.value = true
    view.value = 'records'
    await nextTick()
    const opened = await recordWorkspace.value?.openRecord(recordId)
    if (!opened) {
      view.value = 'search'
      await nextTick()
      await searchWorkspace.value?.markStale('unreadable')
    }
  })
}
// Show search first, then restore scroll and focus so the hidden detail page's
// height cannot skew the saved position; focus must not scroll on its own.
async function backToSearch() {
  if (historyLocked.value) return
  view.value = 'search'
  await nextTick()
  await searchWorkspace.value?.restore(searchReturn.value, searchReturnGroup.value)
}

async function historyRun(state: HistoryState, action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; state.error = ''; notice.value = ''
  try { await action() }
  catch (cause) {
    state.error = cause instanceof Error ? cause.message : '读取失败，输入已保留，可以重试。'
    if (cause instanceof ApiError && ['REVISION_CONFLICT', 'PROPOSAL_CONTENT_CHANGED', 'ACTION_ALREADY_COMPENSATED', 'ACTION_UNDO_UNSUPPORTED', 'NOT_FOUND', 'PROPOSAL_EXPIRED'].includes(cause.code)) {
      state.detailStale = true; state.stale = true
    }
  } finally { busy.value = false }
}
async function readHistoryDetail(goalId: string, state: HistoryState, actionId: string, resetSourceReview = false) {
  const current = await api<HistoryDetail>(`/api/goals/${goalId}/history/${actionId}`)
  const changed = !!state.detail && (state.detail.action.action_id !== actionId || state.detail.basis_digest !== current.basis_digest)
  state.detail = current; state.detailStale = false
  if (changed) { state.stale = !!state.proposal; state.source = null; state.sourceError = '' }
  if (resetSourceReview) { state.sourceReviewIds = []; state.source = null; state.sourceError = '' }
  if (state.proposal && (state.proposal.base_revision !== current.revision || state.proposal.options.some(o => o.changes.basis_digest !== current.basis_digest))) state.stale = true
  return current
}
async function loadHistory(offset = 0) {
  const goal = historyGoal.value, state = historyState.value
  if (!goal || !state || historyBlocked.value) return
  await historyRun(state, async () => {
    const list = await api<HistoryList>(`/api/goals/${goal.id}/history?offset=${offset}&limit=7`)
    state.list = list
    if (state.detail && state.detail.revision !== list.revision) { state.detailStale = true; state.stale = true }
    if (state.savedActionId) {
      await readHistoryDetail(goal.id, state, state.savedActionId, true)
      state.savedActionId = null
    }
  })
}
async function openHistory(actionId: string) {
  const goal = historyGoal.value, state = historyState.value
  if (!goal || !state || historyBlocked.value) return
  if ((state.draft || state.proposal) && state.detail?.action.action_id !== actionId) {
    state.error = '输入与预览已保留，请先放弃预览或退出恢复草稿，再看另一操作。'; return
  }
  await historyRun(state, () => readHistoryDetail(goal.id, state, actionId, true).then(() => {}))
}
async function prepareHistory(scope: CompensationScope) {
  const goal = historyGoal.value, state = historyState.value
  if (!goal || !state?.detail || historyBlocked.value || goal.status !== 'active' || state.confirmAttempt) return
  await historyRun(state, async () => {
    const oldBasis = state.detail!.basis_digest, actionId = state.detail!.action.action_id
    const current = await readHistoryDetail(goal.id, state, actionId)
    if (current.basis_digest !== oldBasis || current.goal_status !== 'active') {
      state.error = '当前依据已变化，请重新核对任务与范围，再生成预览。'; return
    }
    const result = await historySend<{ proposal: HistoryProposal; revision: number }>(`/api/goals/${goal.id}/history/${actionId}/compensation-proposals`, {
      ...scope, basis_digest: current.basis_digest, expected_revision: current.revision,
      replaces_proposal_id: state.proposal?.base_revision === current.revision ? state.proposal.id : undefined,
    })
    state.proposal = result.proposal; state.stale = false
  })
}
const historySend = commandSender()
async function confirmHistory(optionId: string) {
  const goal = historyGoal.value, state = historyState.value
  const option = state?.proposal?.options.find(o => o.option_id === optionId)
  if (!goal || !state?.proposal || !state.detail || !option || historyBlocked.value || goal.status !== 'active'
    || state.stale || state.detailStale || state.sourceReviewIds.length || state.proposal.state !== 'pending'
    || Date.parse(state.proposal.expires_at) <= Date.now() || !option.impact.complete || !option.changes.plans.length || !option.impact.changed_tasks) return
  await historyRun(state, async () => {
    const current = await readHistoryDetail(goal.id, state, state.detail!.action.action_id)
    if (current.goal_status !== 'active' || current.basis_digest !== option.changes.basis_digest || current.revision !== state.proposal!.base_revision) {
      state.stale = true; state.error = '当前依据已变化，请放弃旧预览并重新核对。'; return
    }
    state.confirmAttempt = { path: `/api/proposals/${state.proposal!.id}/confirm`, body: {
      option_id: option.option_id, payload_digest: option.payload_digest, expected_revision: state.proposal!.base_revision,
    } }
    await finishHistoryConfirmation(goal.id, state)
  })
}
async function finishHistoryConfirmation(goalId: string, state: HistoryState) {
  if (!state.confirmAttempt) return
  let result: { action_id: string; revision: number }
  try {
    result = await state.confirmSender(state.confirmAttempt.path, state.confirmAttempt.body)
  } catch (cause) {
    if (cause instanceof ApiError && !isUnknownOutcome(cause)) state.confirmAttempt = null
    throw cause
  }
  state.confirmAttempt = null; state.savedActionId = result.action_id
  state.proposal = null; state.draft = false; state.stale = false; state.detailStale = true
  revision.value = result.revision
  notice.value = '补偿安排已保存，旧版本和当前事实保留。'
  try {
    await refresh()
    state.list = await api<HistoryList>(`/api/goals/${goalId}/history?offset=0&limit=7`)
    await readHistoryDetail(goalId, state, result.action_id, true)
    state.savedActionId = null
  } catch {
    state.error = '补偿已保存，但读回失败。点击“重新读取历史”查看结果，不能重复应用。'
  }
}
async function retryHistoryConfirmation() {
  const goal = historyGoal.value, state = historyState.value
  if (goal && state?.confirmAttempt) await historyRun(state, () => finishHistoryConfirmation(goal.id, state))
}
async function rejectHistory() {
  const state = historyState.value
  if (!state?.proposal || state.confirmAttempt) return
  await historyRun(state, async () => {
    await historySend(`/api/proposals/${state.proposal!.id}/reject`, {})
    state.proposal = null; state.stale = false
  })
}
async function openHistorySource(recordId: string) {
  const state = historyState.value, goal = historyGoal.value
  if (!state?.detail || !goal) return
  await historyRun(state, async () => {
    state.source = null; state.sourceError = ''
    try {
      const source = await api<RecordDetail>(`/api/records/${recordId}`)
      const current = await readHistoryDetail(goal.id, state, state.detail!.action.action_id)
      const related = current.sources.some(s => s.record_id === recordId)
      if (!related || source.record.id !== recordId || source.revision !== current.revision) {
        state.stale = true; state.detailStale = true; state.sourceError = '来源与当前历史材料不一致，请重新读取操作详情。'; return
      }
      state.source = source; state.sourceReviewIds = state.sourceReviewIds.filter(id => id !== recordId)
    } catch (cause) {
      if (!state.sourceReviewIds.includes(recordId)) state.sourceReviewIds.push(recordId)
      state.sourceError = cause instanceof Error ? `来源未能读回：${cause.message}。请重读这一条来源。` : '来源读取失败，请重新读取这一条。'
    }
  })
}
function closeHistorySource() {
  const state = historyState.value
  if (state) { state.source = null; state.sourceError = '' }
}
async function refreshVisibleHistory() {
  const goal = historyGoal.value, state = historyState.value
  if (!goal || !state?.detail || view.value !== 'list' || busy.value) return
  await historyRun(state, () => readHistoryDetail(goal.id, state, state.detail!.action.action_id).then(() => {}))
}
watch(() => `${view.value}|${historyGoal.value?.id ?? ''}`, () => { void refreshVisibleHistory() })
function focusHistory() { void refreshVisibleHistory() }
window.addEventListener('focus', focusHistory)
onBeforeUnmount(() => window.removeEventListener('focus', focusHistory))
onMounted(() => run(async () => { await startSession(); await refresh(); ready.value = true }))
</script>

<template>
  <main v-if="restoreCompleted" id="workspace" class="restore-complete" tabindex="-1">
    <p class="mode-label">本地工作空间</p>
    <h1>资料已恢复</h1>
    <p>旧界面与未保存输入已清除。重新打开后，查看恢复的资料。</p>
    <p class="muted">恢复前的安全副本已保留。<template v-if="restoreCompleted.safety_artifact">可在数据管理中下载。</template><template v-else>重新打开后，可在数据管理核对备份状态。</template></p>
    <button type="button" class="primary" @click="reload">重新打开工作空间</button>
  </main>
  <a v-if="!restoreCompleted" class="skip-link" href="#workspace">跳到主要内容</a>
  <div v-if="!restoreCompleted" class="app-shell">
    <div class="main-shell">
      <AppNavigation :active="activeNavigation" :pending="busy" :draft-status="operation.phase === 'unknown' ? 'unknown' : draftView.status === 'saved' && draftView.hasContent ? 'saved-draft' : draftView.status === 'editing' ? 'unsaved' : 'clean'" @navigate="requestNavigate" @open-settings="guardLeave('设置', () => { view = 'settings' })" />
      <main id="workspace" tabindex="-1">
        <div v-if="leaveBanner" class="leave-banner" role="status">
          <strong>{{ leaveBanner.title }}</strong>
          <span>{{ leaveBanner.reason }}</span>
          <button v-for="action in leaveBanner.actions" :key="action.id" type="button" @click="resolveLeave(action.id)">{{ action.label }}</button>
        </div>
        <div v-if="error" class="feedback error" role="alert">{{ error }}<button v-if="!ready" type="button" @click="reload">重新打开</button><button v-if="canRegenerate" :disabled="busy" @click="regenerate">刷新并重新预览</button></div>
        <p v-if="notice" class="feedback success" role="status">{{ notice }}</p>
        <p v-if="!ready && !error" class="loading-state" role="status">正在连接本地工作空间…</p>
        <DataMaintenancePanel v-if="ready && dataVisited" v-show="view==='data'" :active="view==='data'" :revision="revision" @busy="busy=$event" @draft="dataDraft=$event" @preview="dataPreview=$event" @restored="finishRestore" @back="backFromDataMaintenance" />
        <section v-if="ready && view === 'settings'" class="settings-home">
          <p class="eyebrow">工作空间</p><h1>设置</h1><p class="muted">配置服务，管理保存在本机的资料。</p>
          <div class="settings-options"><button @click="openAiSettings"><strong>AI 服务设置</strong><span>模型、凭据与用量预算</span><span aria-hidden="true">↗</span></button><button @click="openDataMaintenance"><strong>数据管理</strong><span>导出、备份与恢复</span><span aria-hidden="true">↗</span></button><button @click="openMemory(null)"><strong>个人记忆</strong><span>核对并管理给 AI 使用的背景</span><span aria-hidden="true">↗</span></button></div>
        </section>
        <section v-if="ready && view === 'assistant'" class="assistant-home">
          <p class="eyebrow">AI 助手</p><h1>一起把想法变成下一步。</h1><p class="muted">从你正在做的事情出发。建议先核对，再由你决定是否采用。</p>
          <div class="assistant-options"><button class="assistant-option" @click="startGoalAssistant"><span class="assistant-number">01</span><strong>整理一个目标</strong><span>带着目标和已填写的内容，补全可执行的计划。</span><span class="assistant-link">开始整理 →</span></button><button class="assistant-option" @click="requestNavigate('records')"><span class="assistant-number">02</span><strong>回看成长记录</strong><span>在一条记录中选择 AI，整理完成事实与心得。</span><span class="assistant-link">打开成长记录 →</span></button><button class="assistant-option" @click="requestNavigate('today')"><span class="assistant-number">03</span><strong>重新安排下一步</strong><span>从日程的「更多 → 调整安排」核对延期与恢复。</span><span class="assistant-link">回到日程 →</span></button></div>
          <button class="text-button" @click="guardLeave('AI 服务设置', openAiSettings)">配置 AI 服务与用量预算</button>
        </section>
        <div v-if="ready && aiVisited" v-show="view==='ai'" :class="{ 'context-assistant': aiReturn === 'create' }">
          <div v-if="aiReturn === 'create'" class="context-assistant-heading"><span>AI 助手 · 当前目标</span><button :disabled="busy" @click="aiPanelRef?.returnToContext()">取消本次 AI，返回目标编辑</button></div>
          <AiSettingsPanel ref="aiPanelRef" :entry="aiEntry" :active="view==='ai'" :revision="revision" :goals="goals" @busy="busy=$event" @draft="aiDraft=$event" @preview="aiPreview=$event" @adopt="adoptAiCandidate" @back="backFromAiSettings" />
        </div>
        <RecordWorkspace v-if="ready && recordsVisited" ref="recordWorkspace" v-show="view==='records'" :active="view==='records'" :adopted-fact="pendingAiCandidate?.kind === 'record_facts' ? { ...pendingAiCandidate, record_id: aiEntry?.record_id ?? null } : null" :plans="allPlans" :on-saved="syncProgress" :on-refresh="refresh" :on-back="searchReturn ? backToSearch : undefined" @busy="busy=$event" @preview="recordPreview=$event" @open-memory="openMemory" @ask-ai="openAiForRecord" />
        <section v-if="ready && memoryVisited" v-show="view==='memory'" class="memory-page">
          <div class="page-heading"><div><h1>个人记忆</h1><p class="muted">由你选择、核对，再保存。</p></div><button :disabled="busy || memoryLocked" @click="backFromMemory">{{ memoryReturn==='records' ? '返回成长记录' : '返回日程设置' }}</button></div>
          <MemoryWorkspace :active="view==='memory'" :revision="revision" :source-record-id="memorySourceId" :on-saved="refresh" :on-back="backFromMemory" @busy="busy=$event" @preview="memoryPreview=$event" @draft="memoryDraft=$event" />
        </section>
        <SearchWorkspace v-if="ready && searchVisited" ref="searchWorkspace" v-show="view==='search'" :active="view==='search'" :revision="revision" @busy="busy=$event" @open-goal="openSearchGoal" @open-task="openSearchTask" @open-record="openSearchRecord" />
        <KeepAlive>
          <TimeSettings v-if="ready && (view === 'today' || view === 'time')" ref="timeSettingsRef" :plans="allPlans" :on-progress-saved="syncProgress" :ai-advice="pendingAiCandidate?.kind === 'recovery_plan' ? pendingAiCandidate : null" @busy="busy=$event" @preview="timePreview=$event" @draft="timeDraft=$event" @saved="timeSettingsSaved" @go-goals="guardLeave('我的目标', () => navigate('list'))" @quick-goal="quickGoalEntry?.expand()" @ask-ai="openAiForRecovery">
            <template #default><QuickGoal ref="quickGoalEntry" v-model="quickMessage" :disabled="busy || timePreview || timeDraft" @create="requestCreate" /></template>
            <template #settings-actions><button @click="guardLeave('个人记忆', () => openMemory(null))">个人记忆</button></template>
          </TimeSettings>
        </KeepAlive>
        <div v-if="ready" v-show="view === 'list'" class="goals-view">
          <div class="page-heading"><div><h1>我的目标</h1><p class="muted">计划可以调整，每一步都有依据。</p></div><button class="primary" :disabled="busy || milestoneDraft || milestonePreview || historyLocked" @click="requestCreate()">建立目标</button></div>
          <section class="goal-ai-entry" aria-label="AI目标规划"><div><h2>让 AI 帮你规划目标</h2><p>描述想完成的事，结合你主动选择的目标背景，整理可修改的步骤与安排。</p></div><button :disabled="busy || milestoneDraft || milestonePreview || historyLocked" @click="guardLeave('AI目标规划', openGoalPlanning)">AI 规划目标 <span aria-hidden="true">→</span></button></section>
          <div ref="goalTabs" class="goal-section-tabs" aria-label="目标范围"><button :class="{ active: !showDeleted }" :aria-pressed="!showDeleted" :disabled="busy || milestoneDraft || milestonePreview || historyLocked" @click="showDeleted=false">已保存目标（{{ goals.length }}）</button><button :class="{ active: showDeleted }" :aria-pressed="showDeleted" :disabled="busy || milestoneDraft || milestonePreview || historyLocked" @click="showDeleted=true">已删除（{{ deletedGoals.length }}）</button></div>
          <section v-if="showDeleted" class="deleted-goals" aria-label="已删除目标"><h2>已删除的目标</h2><p class="muted">任务状态与历史计划保留，恢复后请核对原日期。</p><p v-if="!deletedGoals.length" class="empty-state">没有已删除的目标。</p><div v-for="goal in deletedGoals" :key="goal.id" class="deleted-goal-row"><div><strong>{{ goal.title }}</strong><p class="muted small">原期限 {{ goal.deadline }}</p></div><button class="text-button" :disabled="busy || historyLocked" :aria-label="`查看阶段：${goal.title}`" @click="archivedStageGoal=goal">查看阶段历史</button><button class="text-button" :disabled="busy || historyLocked" :aria-label="`查看操作历史：${goal.title}`" @click="archivedHistoryGoal=goal">查看操作历史</button><button :disabled="busy || milestoneDraft || milestonePreview || historyLocked" :aria-label="`恢复目标：${goal.title}`" @click="beginRemoval('restore', goal)">恢复目标</button></div></section>
          <section v-else-if="!goals.length" class="empty-state"><h2>从一个小目标开始</h2><p>描述目标，设置每周时间，再检查一份可行的计划。</p><p class="muted small">也可以在日程页直接写下想做的事。</p></section>
          <div v-else class="workspace-grid">
            <nav class="goal-list" aria-label="已保存目标"><button v-for="goal in goals" :key="goal.id" class="goal-row" :class="{ active: selected?.goal.id === goal.id }" :disabled="busy || milestoneDraft || milestonePreview || historyLocked" @click="openGoal(goal)"><strong>{{ goal.title }}</strong><span>期限 {{ goal.deadline }} <span aria-hidden="true">→</span></span></button></nav>
            <section v-if="selected" class="goal-detail" aria-label="当前目标计划"><div class="goal-detail-heading"><div><p class="eyebrow">已保存 · 计划 v{{ selected.current_plan.version }} · {{ selected.goal.status==='completed' ? '目标已完成' : '目标进行中' }}</p><h2>{{ selected.goal.title }}</h2></div><div><button v-if="searchReturn" class="text-button" :disabled="busy" @click="backToSearch">← 返回搜索</button> <button class="danger-text" :disabled="busy || milestoneDraft || milestonePreview || historyLocked" @click="beginRemoval('delete', selected.goal)">删除目标</button></div></div><p class="muted">完成标准：{{ selected.goal.success_criteria }}</p><div class="detail-meta"><span>期限 {{ selected.goal.deadline }}</span></div>
              <GoalProgress :plan="selected" :disabled="busy || milestoneDraft || milestonePreview || historyLocked" :today="today" :locate="locateTaskId" @change="updateTask" />
              <div class="goal-acceptance"><button v-if="selected.goal.status==='completed'" :disabled="busy || milestoneDraft || milestonePreview || historyLocked" @click="updateGoal('active')">重新打开目标</button><template v-else><button :disabled="busy || milestonePreview || milestoneDraft || historyLocked || completedCount!==activeTaskCount" @click="goalConfirm=true">确认目标已完成</button><p class="muted small">先确认各项任务完成，再亲自核对目标的完成标准。</p><div v-if="goalConfirm" class="status-confirmation"><p>确认已达到：{{ selected.goal.success_criteria }}</p><div class="secondary-actions"><button class="primary" :disabled="busy || milestoneDraft || milestonePreview || historyLocked" @click="updateGoal('completed')">我已核对，确认目标达成</button><button :disabled="busy || milestoneDraft || milestonePreview || historyLocked" @click="goalConfirm=false">继续推进</button></div></div></template></div>
              <MilestoneWorkspace :goal="selected.goal" :active="view==='list' && !showDeleted" :disabled="busy || historyLocked" :on-saved="syncProgress" @busy="busy=$event" @preview="milestonePreview=$event" @draft="milestoneDraft=$event" />
              <p v-if="historyState?.confirmAttempt" class="feedback error" role="status">确认结果尚未读回。重试使用原请求，不会重复保存。<button :disabled="busy" @click="retryHistoryConfirmation">重试确认结果</button></p>
              <KeepAlive><GoalHistory v-if="historyBindings" :key="selected.goal.id" v-bind="historyBindings" /></KeepAlive>
            </section><p v-else class="muted">选择一个目标查看计划。</p>
          </div>
          <div v-if="showDeleted && archivedHistoryGoal && historyBindings" class="goal-detail">
            <button class="text-button" :disabled="busy" @click="archivedHistoryGoal=null">退出操作历史</button>
            <GoalHistory :key="archivedHistoryGoal.id" v-bind="historyBindings" />
          </div>
          <MilestoneWorkspace v-if="showDeleted && archivedStageGoal" :goal="archivedStageGoal" :active="view==='list' && showDeleted" :disabled="busy" :on-saved="syncProgress" @busy="busy=$event" />
        </div>
        <section v-if="ready && (view === 'create' || (view === 'ai' && aiReturn === 'create'))" class="form-surface">
          <button class="text-button back-button" :disabled="busy" @click="requestNavigate('list')">← 返回目标</button><p class="eyebrow">建立目标 · 第一步</p><h1>你想完成什么？</h1><p class="muted">写下想做的事，自动填入目标名称和完成标准，再核对安排。</p><button type="button" class="text-button" :disabled="busy" @click="loadDemo">载入建模演示</button>
          <form @submit.prevent="generate"><label>用自己的话描述<textarea v-model="message" rows="3" maxlength="8000" required :disabled="busy" @input="describe" /></label><label>目标名称<input id="goal-title" v-model="title" maxlength="160" required :disabled="busy" @input="markTitle" /></label><label>怎样算完成<textarea id="goal-criteria" v-model="criteria" rows="2" maxlength="2000" required :disabled="busy" @input="criteriaEdited=true; leaveDemo()" /></label>
            <p v-if="!demoMode && recognitionNote" class="recognition-note" role="status">{{ recognitionNote }}</p><p v-if="demoMode" class="muted">正在使用固定建模演示任务；修改上面的目标内容会退出演示。</p>
            <fieldset v-else @input="tasksEdited=true" @change="tasksEdited=true"><legend>你的任务与估时</legend><p class="muted small">一次性任务尽早安排；每天重复从开始日期展开到目标期限，每天可独立标记完成。</p>
              <div v-for="(task,index) in inputTasks" :key="task.task_key" class="task-edit task-with-cadence">
                <label>任务 {{ index+1 }}<input v-model="task.title" required maxlength="160" :disabled="busy" placeholder="例如：阅读一篇英语短文" /></label>
                <label>重复频率<select v-model="taskCadence[task.task_key]" :disabled="busy"><option :value="undefined">只做一次</option><option value="daily">每天重复</option></select></label>
                <label>{{ taskCadence[task.task_key] === 'daily' ? '每次预计时长' : '预计时长' }}<DurationInput :model-value="task.estimated_minutes || null" :max-minutes="taskCadence[task.task_key] === 'daily' ? 1440 : 43200" :disabled="busy" :aria-label="`任务 ${index+1} 预计时长`" @update:model-value="task.estimated_minutes = $event ?? 0; task.estimate_source = 'user'" @validity="taskDurationValidity[task.task_key]=$event" /></label>
                <p v-if="taskCadence[task.task_key] === 'daily'" class="cadence-note">将在 {{ startOn }} 至 {{ deadline }} 每天安排一次，每次 {{ task.estimated_minutes }} 分钟。</p>
                <button type="button" class="text-button" :disabled="busy || inputTasks.length===1" @click="inputTasks.splice(index,1); tasksEdited=true">移除这项任务</button>
              </div><button type="button" :disabled="busy || inputTasks.length>=100" @click="inputTasks.push(blankTask()); tasksEdited=true">＋ 添加任务</button>
            </fieldset>
            <div class="field-pair"><label>开始安排<input id="goal-start" v-model="startOn" @input="datesEdited=true" type="date" required :disabled="busy" /></label><label>目标期限（包含当天）<input id="goal-deadline" v-model="deadline" @input="datesEdited=true" type="date" required :min="startOn" :disabled="busy" /></label></div>
            <TimeBudgetEditor v-model="capacity" :start-on="startOn" :end-on="deadline" :confirmed-days="sharedDays" :disabled="busy" @validity="timeBudgetValid = $event" />
            <div class="form-actions"><p class="muted small">本次计划预览在本机生成；请核对后再确认保存。</p><div class="secondary-actions"><button type="button" :disabled="busy" @click="openAiForGoal">让 AI 参考这次输入（可选）</button></div>
              <p class="draft-state small" role="status">
                <template v-if="draftView.status === 'saved'">已保存草稿，重启后可恢复。</template>
                <template v-else-if="draftView.status === 'editing'">编辑尚未保存到本机草稿。</template>
                <template v-else-if="draftView.status === 'saving'">正在保存草稿…</template>
                <template v-else-if="draftView.status === 'failed'">草稿保存失败：{{ draftView.reason }}当前输入仍在页面上。</template>
                <button type="button" class="text-button" :disabled="busy" @click="saveGoalDraft">保存草稿</button>
                <button v-if="draftView.hasContent" type="button" class="text-button" :disabled="busy" @click="discardGoalDraft">放弃本机草稿</button>
              </p>
              <OperationStatus :view="operation" :busy="busy" @action="handleOperationAction" />
              <button class="primary" type="submit" :disabled="busy || !timeBudgetValid || !taskDurationsValid">{{ busy ? '正在检查安排…' : '生成计划预览' }}</button>
            </div>
          </form>
        </section>
        <section v-if="ready && view === 'preview' && currentOption" class="preview-surface"><p class="eyebrow">计划预览 · 尚未保存</p><h1>{{ editing ? '修改这份计划' : currentOption.changes.goal.title }}</h1>
          <template v-if="!editing"><p class="muted">{{ currentOption.changes.goal.success_criteria }}</p><div class="preview-summary"><span>工作量 <strong>{{ currentOption.impact.required_minutes }} 分钟</strong></span><span>剩余可用 <strong>{{ currentOption.impact.available_minutes }} 分钟</strong></span><span>期限 <strong>{{ currentOption.changes.goal.deadline }}</strong></span></div>
            <section class="plan-compact-summary" aria-label="计划任务摘要"><h2>安排概要</h2><div v-for="(group,index) in previewTaskGroups" :key="index" class="plan-compact-row"><strong>{{ group.title }}</strong><span>{{ group.daily ? group.count+'项每日任务' : '单项任务' }} · 合计 {{ group.minutes }} 分钟</span></div><p class="muted small">{{ days.length }} 天的安排保留在下方明细中，展开后按周查看。</p></section>
            <details class="plan-date-details"><summary>按日期查看安排（{{ days.length }} 天）</summary><div v-for="day in previewPageDays" :key="day" class="schedule-day"><h3>{{ day }}</h3><ol><li v-for="item in currentOption.changes.allocations.filter(a => a.local_date === day)" :key="item.task_key + '-' + item.order"><span>{{ taskTitle(item.task_key) }}</span><span>{{ item.planned_minutes }} 分钟</span></li></ol></div><nav v-if="days.length>7" class="plan-date-pagination" aria-label="计划日期分页"><button :disabled="previewDayPage===0" @click="previewDayPage--">前7天</button><span>第 {{ previewDayPage+1 }} / {{ Math.ceil(days.length/7) }} 页</span><button :disabled="(previewDayPage+1)*7>=days.length" @click="previewDayPage++">后7天</button></nav></details>
            <details class="assumptions"><summary>查看依据与共享时间</summary><ul><li v-for="assumption in currentOption.assumptions" :key="assumption">{{ assumption }}</li></ul><p v-if="currentOption.impact.reserved_minutes">其他目标已占用 {{ currentOption.impact.reserved_minutes }} 分钟，保持原安排。</p><div class="capacity-list"><p v-for="day in currentOption.changes.availability_days" :key="day.local_date">{{ day.local_date }}：净预算 {{ day.available_minutes }} 分钟</p></div></details><p class="muted small">确认后将一起保存目标、{{ currentOption.changes.tasks.length }} 个待办任务和每日安排。预览有效 30 分钟。</p>
            <div class="form-actions"><div class="secondary-actions"><button :disabled="busy || !!appliedGoalId" @click="reject">放弃预览</button><button :disabled="busy || !!appliedGoalId" @click="beginEdit">修改计划</button></div>
              <OperationStatus :view="operation" :busy="busy" @action="handleOperationAction" />
              <button class="primary" :disabled="busy" @click="confirm">{{ busy ? '正在保存…' : appliedGoalId ? '查看已保存目标' : '确认并保存' }}</button>
            </div>
          </template>
          <form v-else @submit.prevent="saveEdit"><label>目标名称<input v-model="editing.goal.title" required maxlength="160" :disabled="busy" @input="editGoalTitle" /></label><label>完成标准<textarea v-model="editing.goal.success_criteria" required maxlength="2000" :disabled="busy" /></label>
            <fieldset><legend>任务与估时 · 合计 {{ totalMinutes }} 分钟</legend><div v-for="(task, index) in editing.tasks" :key="task.task_key" class="task-edit"><label>任务 {{ index + 1 }}<input v-model="task.title" required maxlength="160" :disabled="busy" /></label><label>预计分钟<DurationInput :model-value="task.estimated_minutes || null" :max-minutes="43200" :disabled="busy" :aria-label="`预览任务 ${index+1} 预计时长`" @update:model-value="task.estimated_minutes = $event ?? 0; task.estimate_source = 'user'" @validity="taskDurationValidity[task.task_key]=$event" /></label><p v-if="task.task_type==='daily_practice'" class="cadence-note">每日练习 · 安排在 {{ task.due_on }}</p><p class="muted small">{{ task.depends_on.length ? '在 ' + task.depends_on.map(taskTitle).join('、') + ' 之后' : '没有前置任务' }}</p></div></fieldset>
            <TimeBudgetEditor v-model="editing.availability_days" :start-on="editingStartOn" :end-on="editing.goal.deadline" :confirmed-days="sharedDays" :disabled="busy" @validity="timeBudgetValid = $event" /><div class="form-actions"><button type="button" :disabled="busy" @click="editing = null">取消修改</button>
              <OperationStatus :view="operation" :busy="busy" @action="handleOperationAction" />
              <button class="primary" type="submit" :disabled="busy || !timeBudgetValid || !taskDurationsValid">{{ busy ? '正在重新检查…' : '重新检查并预览' }}</button></div>
          </form>
        </section>
        <GoalLifecycleDialog :target="removalTarget" :busy="busy" :error="removalError" :stale="removalStale" @confirm="confirmRemoval" @cancel="closeRemoval" @reload="reloadRemoval" />
      </main><footer class="workspace-footer">数据保存在本机 · 每次重要修改由你确认</footer>
    </div>
  </div>
  <LeaveConfirm v-if="leaveDialogPlan" :plan="leaveDialogPlan" :error="error" :target-label="pendingLeaveAction?.label ?? ''" @choose="resolveLeave" @close="resolveLeave('stay')" />
</template>

<style scoped>
/* 导航离开提示：固定位置说明原因并给处理入口，避免导航无解释灰掉（U07） */
.leave-banner { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin: 0 0 14px; padding: 10px 14px; border: 1px solid var(--border, #d8c9a8); border-radius: 8px; background: var(--nav-active, #f6efdf); color: var(--ink, #2b2b2b); font-size: 13px; }
.leave-banner strong { font-size: 13px; }
.leave-banner span { flex: 1 1 260px; color: var(--muted); }
.leave-banner button { padding: 4px 10px; font-size: 12px; }
.data-entry { display: block; width: 100%; text-align: left; margin-bottom: 14px; background: transparent; border-color: transparent; font-size: 13px; color: var(--muted); }
.data-entry.active { color: var(--accent); background: var(--nav-active); }
.draft-state { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 8px 0 0; color: var(--muted); }
.draft-state .text-button { margin-left: auto; }
.restore-complete { width: min(100% - 40px, 680px); margin: 12vh auto; padding: 24px 0; }
.restore-complete > p { max-width: 60ch; }
.restore-complete > button { margin-top: 16px; }
.data-entry-mobile { display: none; }
@media (max-width: 820px) {
  .data-entry-mobile { display: inline-flex; align-items: center; padding: 6px 10px; font-size: 12px; }
}
</style>
