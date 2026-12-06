<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { api, ApiError, commandSender } from '../api'
import type { SavedPlan } from '../api'
import RecordProgress from './RecordProgress.vue'
import type { ConfirmRecordResult, ConfirmRevisionResult, GrowthRecord, RawRevision, RecordAnalysisResponse, RecordDetail, RecordFact, RecordList, RecordProposal, RecordRecognition, RevisionProposal, SaveRecordBody, SaveRecordResult } from '../record-api'

const props = defineProps<{ active: boolean; plans: SavedPlan[]; onSaved: (revision: number) => Promise<void>; onRefresh: () => Promise<void>; onBack?: () => Promise<void>; adoptedFact?: Record<string, unknown> | null }>()
const emit = defineEmits<{
  busy: [value: boolean]
  preview: [value: boolean]
  openMemory: [recordId: string]
  askAi: [{ id: string; text: string }]
}>()
// The parent can jump straight to one record when a search result is opened.
defineExpose({ openRecord: (id: string) => openRecord(id), desktopCloseLocked: () => rawLocked.value || pending.value || revising.value || !!raw.value || desktopFactDrafts.size > 0 })
const contract = '<!-- THESIS: 原文先保存，事实编辑后一次明确保存，待补充内容随时回来核对。 OWN-WORLD: 继承 B 澄空周历的瓷白工作面、湖蓝操作与系统中文字体。 STORY: 保存原文后本机补建议，人工字段优先；事实表单就是核对面，失败保留同一请求重试。 FIRST VIEWPORT: 短输入和七条历史；详情呈现核对字段，任务关联按记录日期筛选，原文与识别工具按需展开。 FORM: 分隔行与互斥视图，不叠加重复确认屏或汇总。 -->'
const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date())
const raw = ref(''), occurred = ref(today), busy = ref(false), error = ref(''), notice = ref('')
let running: Promise<void> | null = null
const loaded = ref(false), revision = ref(0), items = ref<GrowthRecord[]>([]), total = ref(0), offset = ref(0)
const selected = ref<GrowthRecord | null>(null), proposal = ref<RecordProposal | RevisionProposal | null>(null), editing = ref(true)
const tab = ref<'records' | 'pending' | 'progress'>('records'), listTab = ref<'records' | 'pending'>('records'), revising = ref(false), revisionEditing = ref(true)
const progressVisited = ref(false)
watch(tab,value=>{ if(value==='progress') progressVisited.value=true })
const replacement = ref<RawRevision>({ raw_text:'', occurred_on:null, timezone:'Asia/Shanghai' })
const replacementDrafts = new Map<string,RawRevision>(), manualFields = new Map<string,Set<keyof RecordFact>>()
const recognition = ref<RecordRecognition | null>(null)
const pendingSave = ref<{ body: SaveRecordBody; key: string } | null>(null)
const drafts = new Map<string, RecordFact>()
const desktopFactDrafts = reactive(new Set<string>())
const sendPreview = commandSender(), sendConfirm = commandSender(), sendReject = commandSender()
const analysisTransports = reactive(new Map<string, { body: {expected_revision:number;mode:'local_rules'}; startKey:string; requestId:string|null; runKey:string }>())
const analysisRequest = computed(() => selected.value?.analysis_request)
const analysisLabel = (item: GrowthRecord) => item.confirmed_fact ? '已核对' : item.analysis_request?.effective_state === 'ready' ? '已有建议' : item.analysis_request?.effective_state === 'queued' ? '可继续识别' : item.analysis_request?.effective_state === 'failed' ? '识别失败' : item.analysis_request?.effective_state === 'stale' ? '需重新识别' : '待核对'
const recognizeLabel = computed(() => selected.value && analysisTransports.has(selected.value.id) ? '重试同一识别' : analysisRequest.value?.effective_state === 'queued' ? '继续本地识别' : ['failed','stale'].includes(analysisRequest.value?.effective_state ?? '') ? '重新本地识别' : '本地识别')
function emptyFact(text = '', date: string | null = null): RecordFact {
  return { statement: text.trim(), occurred_on: date, timezone: 'Asia/Shanghai', goal_id: null, task_id: null, duration_minutes: null, task_status: 'keep' }
}
const fact = ref<RecordFact>(emptyFact())
// 在线事实候选：绑定到具体原文，逐条由用户点选；已有未保存草稿时不覆盖。
const aiFacts = ref<Record<string, unknown>[]>([])
watch(
  [() => props.adoptedFact, () => selected.value?.id],
  ([candidate, currentId]) => {
    aiFacts.value = []
    if (!candidate || !currentId) return
    const bound = typeof candidate.record_id === 'string' ? candidate.record_id : null
    if (bound && bound !== currentId) return
    const facts = Array.isArray(candidate.facts) ? (candidate.facts as Record<string, unknown>[]) : []
    aiFacts.value = facts.filter(one => typeof one.statement === 'string' && one.statement.trim())
  },
  { immediate: true },
)

function adoptAiFact(one: Record<string, unknown>) {
  if (!selected.value) return
  if (desktopFactDrafts.has(selected.value.id)) {
    notice.value = '这条原文已有未保存的核对草稿；请先保存或放弃草稿，再采用在线候选。'
    return
  }
  fact.value = {
    statement: String(one.statement ?? '').slice(0, 2000),
    occurred_on:
      typeof one.occurred_on === 'string' ? one.occurred_on : selected.value.occurred_on,
    timezone: 'Asia/Shanghai',
    goal_id: typeof one.goal_id === 'string' ? one.goal_id : null,
    task_id: typeof one.task_id === 'string' ? one.task_id : null,
    duration_minutes:
      typeof one.duration_minutes === 'number' && !Number.isNaN(one.duration_minutes)
        ? one.duration_minutes
        : null,
    task_status: 'keep',
  }
  editing.value = true
  desktopFactDrafts.add(selected.value.id)
  aiFacts.value = []
  notice.value = '已把选中的候选填进核对表单；请逐项核对后再保存，任务状态仍保持原样。'
}
const option = computed(() => proposal.value?.kind==='record_update' ? proposal.value.options[0] : undefined)
const revisionOption = computed(() => proposal.value?.kind==='record_revision' ? proposal.value.options[0] : undefined)
const pending = computed(() => proposal.value?.state === 'pending' || proposal.value?.state === 'needs_input')
const canConfirm = computed(() => pending.value && (proposal.value?.kind==='record_revision' ? !revisionEditing.value : !editing.value) && proposal.value?.base_revision === revision.value && Date.parse(proposal.value.expires_at) > Date.now())
const goalPlan = computed(() => props.plans.find(plan => plan.goal.id === fact.value.goal_id))
const tasks = computed(() => goalPlan.value?.tasks.filter(task => task.status !== 'dropped') ?? [])
const currentTask = computed(() => tasks.value.find(task => task.id === fact.value.task_id))
const taskDateOnly = ref(true)
const taskDates = computed(() => {
  const result = new Map<string,string[]>()
  for (const task of tasks.value) {
    const dates = [...new Set(goalPlan.value?.current_plan.snapshot.allocations.filter(item => item.task_id===task.id).map(item => item.local_date) ?? [])].sort()
    result.set(task.id, dates.length ? dates : task.due_on ? [task.due_on] : [])
  }
  return result
})
const visibleTasks = computed(() => tasks.value.filter(task => !taskDateOnly.value || !fact.value.occurred_on || task.id===fact.value.task_id || !taskDates.value.get(task.id)?.length || taskDates.value.get(task.id)?.includes(fact.value.occurred_on)))
function taskOptionLabel(task: SavedPlan['tasks'][number]) {
  const dates=taskDates.value.get(task.id) ?? []
  const date=dates.length===1 ? dates[0] : dates.length ? dates[0]+'至'+dates.at(-1) : '日期待安排'
  return date+' · '+task.title+' · '+task.estimated_minutes+'分钟 · '+statusName(task.status)
}
const rawLocked = computed(() => busy.value || !!pendingSave.value)
const statusName = (value: string | null) => value === 'done' ? '已完成' : value === 'in_progress' ? '进行中' : value === 'todo' ? '待完成' : value === 'dropped' ? '已移除' : '不改变任务'
const durationName = (value: number | null) => value === null ? '未记录' : `${value} 分钟`
function signature(value: RecordFact) { return JSON.stringify([value.statement, value.occurred_on, value.goal_id, value.task_id, value.duration_minutes, value.task_status]) }
function keepDraft() { if (selected.value && !selected.value.confirmed_fact) drafts.set(selected.value.id, { ...fact.value }) }
watch(fact, keepDraft, { deep: true })
watch(replacement, () => { if(selected.value && revising.value) replacementDrafts.set(selected.value.id,{...replacement.value}) }, { deep:true })
watch(pending, value => emit('preview', value), { immediate: true })

function explain(cause: unknown) {
  if (cause instanceof ApiError && cause.code === 'ENDPOINT_NOT_FOUND') return '当前服务尚未载入这项成长记录功能，请保留输入，更新服务后重新读取。'
  if (cause instanceof ApiError) return cause.message
  return '连接中断，填写内容已保留。请重试同一次操作，或重新读取已保存结果。'
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; emit('busy', true); error.value = ''
  const operation = (async () => {
    try { await action() } catch (cause) { error.value = explain(cause) }
    finally { busy.value = false; emit('busy', false) }
  })()
  running = operation
  try { await operation } finally { if (running === operation) running = null }
}
async function focusDetail() { await nextTick(); document.getElementById('record-detail-title')?.focus() }
async function readList(requestedOffset = offset.value) {
  const filter = tab.value==='pending' ? '&pending_only=true' : '', target = tab.value==='pending' ? 'pending' : 'records'
  let result = await api<RecordList>(`/api/records?limit=7&offset=${requestedOffset}${filter}`)
  if (requestedOffset && requestedOffset >= result.total) { requestedOffset = Math.max(0, Math.floor((result.total - 1) / 7) * 7); result = await api<RecordList>(`/api/records?limit=7&offset=${requestedOffset}${filter}`) }
  items.value = result.items; total.value = result.total; offset.value = requestedOffset; revision.value = result.revision; loaded.value = true; listTab.value=target
}
async function showTab(value: 'records'|'pending'|'progress') {
  if (busy.value || selected.value) return
  tab.value=value
  if(value!=='progress' && listTab.value!==value) await run(()=>readList(0))
}
async function readDetail(id: string) {
  const wasRevising=selected.value?.id===id && revising.value
  const result = await api<RecordDetail>(`/api/records/${id}`)
  selected.value = result.record; revision.value = result.revision
  const incoming = result.proposal
  proposal.value = incoming?.state === 'pending' || incoming?.state === 'needs_input' ? incoming : null
  const incomingFact=incoming?.kind==='record_update' ? incoming.options[0]?.changes.fact : null
  fact.value = drafts.get(id) ? { ...drafts.get(id)! } : incomingFact ? { ...incomingFact } : emptyFact(result.record.raw_text, result.record.occurred_on)
  editing.value = !option.value || proposal.value!.base_revision !== revision.value || signature(fact.value) !== signature(option.value.changes.fact)
  revising.value = !result.record.superseded_by_id && (incoming?.kind==='record_revision' || wasRevising)
  replacement.value = {...replacementDrafts.get(id) ?? (incoming?.kind==='record_revision' ? incoming.options[0]?.changes.replacement : null) ?? {raw_text:result.record.raw_text,occurred_on:result.record.occurred_on,timezone:'Asia/Shanghai'}}
  revisionEditing.value = !revisionOption.value || proposal.value!.base_revision!==revision.value || JSON.stringify(replacement.value)!==JSON.stringify(revisionOption.value.changes.replacement)
  recognition.value=result.record.analysis_request?.usable ? result.record.analysis_request.result : null
  if (incoming?.state === 'expired') notice.value = '原预览已过期，原文保留，请重新预览核对。'
}
async function reload() {
  keepDraft()
  await run(async () => { await props.onRefresh(); await readList(); if (selected.value) await readDetail(selected.value.id) })
}
watch(() => props.active, value => { if (value) void reload() }, { immediate: true })
// The parent jumps straight to one record when a search result is opened. The
// `active` watcher fires its own reload the moment the workspace is shown, so a
// jump must not fight it for the shared busy guard: wait for any in-flight run
// to settle, then read the target detail instead of dropping the jump.
async function openRecord(id: string) {
  if (running) await running
  if (pending.value) return false
  keepDraft(); notice.value = ''; recognition.value = null
  await run(async () => { await readDetail(id); await focusDetail() })
  return selected.value?.id === id && !error.value
}
async function back() {
  if (busy.value || pending.value) return
  keepDraft(); selected.value = null; proposal.value = null; revising.value=false; error.value = ''; notice.value = ''; recognition.value=null
  await nextTick(); document.getElementById(tab.value==='progress' ? 'record-progress-title' : tab.value==='pending' ? 'record-pending-title' : 'record-history-title')?.focus()
}
async function turnPage(change: number) {
  await run(() => readList(Math.max(0, offset.value + change * 7)))
}
async function saveRaw() {
  let createdId: string | null = null
  if (!raw.value.trim() || !loaded.value) return
  notice.value = ''
  await run(async () => {
    if (!pendingSave.value) pendingSave.value = { body: { raw_text: raw.value, occurred_on: occurred.value || null, timezone: 'Asia/Shanghai', expected_revision: revision.value }, key: crypto.randomUUID() }
    let result: SaveRecordResult
    try { result = await api<SaveRecordResult>('/api/records', pendingSave.value.body, pendingSave.value.key) }
    catch (cause) {
      if (cause instanceof ApiError && ['VALIDATION_ERROR', 'REVISION_CONFLICT', 'SESSION_REQUIRED', 'ACTION_DENIED', 'ORIGIN_DENIED', 'STORAGE_UNAVAILABLE'].includes(cause.code)) pendingSave.value = null
      if (pendingSave.value) error.value = '保存结果尚未确定，请重试同一次保存；原文已保留。'
      if (pendingSave.value) return
      throw cause
    }
    createdId = result.record.id
    pendingSave.value = null; raw.value = ''; occurred.value = today; revision.value = result.revision
    selected.value = result.record; fact.value = emptyFact(result.record.raw_text, result.record.occurred_on); proposal.value = null; editing.value = true; revising.value=false; recognition.value=null
    offset.value = 0; notice.value = '原文已保存在本机。可以现在核对，也可以稍后处理。'
    await focusDetail()
    try { await props.onSaved(result.revision); await readList() }
    catch { error.value = '原文已保存，但读取失败，请重新读取；不用再保存同一条。' }
  })
  if (createdId && selected.value?.id===createdId && !error.value) await recognize()
}
function mark(...fields: (keyof RecordFact)[]) { if(!selected.value)return; const values=manualFields.get(selected.value.id) ?? new Set<keyof RecordFact>(); fields.forEach(field=>values.add(field)); manualFields.set(selected.value.id,values); desktopFactDrafts.add(selected.value.id) }
function chooseGoal() { fact.value.task_id = null; fact.value.task_status = 'keep'; mark('goal_id','task_id','task_status') }
function chooseTask() { fact.value.task_status = 'keep'; mark('task_id','task_status') }
function setMinutes(event: Event) { const value = (event.target as HTMLInputElement).value; fact.value.duration_minutes = value === '' ? null : Number(value); mark('duration_minutes') }
function setFactDate(event: Event) { fact.value.occurred_on = (event.target as HTMLInputElement).value || null; mark('occurred_on') }
async function recognize() {
  if(!selected.value || pending.value)return
  const recordId=selected.value.id
  await run(async()=>{
    let transport=analysisTransports.get(recordId)
    if(!transport) {
      transport={body:{expected_revision:revision.value,mode:'local_rules'},startKey:crypto.randomUUID(),requestId:analysisRequest.value?.effective_state==='queued' ? analysisRequest.value.id : null,runKey:crypto.randomUUID()}
      analysisTransports.set(recordId,transport)
    }
    try {
      if(!transport.requestId) {
        const saved=await api<RecordAnalysisResponse>(`/api/records/${recordId}/analysis-requests`,transport.body,transport.startKey)
        transport.requestId=saved.request.id
      }
      const result=await api<RecordAnalysisResponse>(`/api/record-analysis/${transport.requestId}/run`,{},transport.runKey)
      analysisTransports.delete(recordId)
      if(selected.value?.id===recordId) selected.value={...selected.value,analysis_request:result.request}
      notice.value='识别请求已保存在本机。'
    } catch(cause) {
      if(cause instanceof ApiError && ['VALIDATION_ERROR','REVISION_CONFLICT','RECORD_SUPERSEDED','RECORD_ALREADY_CONFIRMED','SESSION_REQUIRED','ORIGIN_DENIED','ACTION_DENIED','STORAGE_UNAVAILABLE','NOT_FOUND','ENDPOINT_NOT_FOUND'].includes(cause.code)) analysisTransports.delete(recordId)
      if(analysisTransports.has(recordId)) { error.value='识别结果尚未确定，原文和手动填写保留。请重试同一识别，也可以稍后回来。'; return }
      throw cause
    }
    keepDraft()
    try { await readDetail(recordId); await readList() }
    catch { error.value='识别请求已保存，但读取失败。请重新读取；原文和手动填写保留。'; return }
    if(analysisRequest.value?.usable) applyCurrentSuggestion()
    else error.value=analysisRequest.value?.error_message ?? '识别尚未结束，可以继续识别或手动核对。'
  })
}
async function adoptSuggestion() {
  if(!selected.value || pending.value)return
  const recordId=selected.value.id, requestId=analysisRequest.value?.id
  keepDraft(); notice.value=''
  await run(async()=>{
    await readDetail(recordId)
    if(analysisRequest.value?.id!==requestId) { error.value='识别材料已变化，请查看当前状态后再采用。'; return }
    if(!applyCurrentSuggestion()) error.value=analysisRequest.value?.error_message ?? '当前建议已不可采用，请核对最新原文和状态。'
  })
}
function applyCurrentSuggestion() {
  const request=analysisRequest.value
  if(!selected.value || pending.value || !editing.value || selected.value.confirmed_fact || selected.value.superseded_by_id || !request?.usable || request.base_revision!==revision.value || !request.result)return false
  const manual=manualFields.get(selected.value.id) ?? new Set<keyof RecordFact>(), suggested=request.result.fact
  for(const name of ['statement','occurred_on','duration_minutes','goal_id'] as const) { if(!manual.has(name)) Object.assign(fact.value,{[name]:suggested[name]}) }
  if(!manual.has('task_id') && fact.value.goal_id===suggested.goal_id) fact.value.task_id=suggested.task_id
  recognition.value=request.result; notice.value='已从原文补充本地建议，手动修改优先；核对用时和关联后保存即可。'
  return true
}
async function startRevision() {
  if(!selected.value || pending.value || selected.value.superseded_by_id)return
  replacement.value={...replacementDrafts.get(selected.value.id) ?? {raw_text:selected.value.raw_text,occurred_on:selected.value.occurred_on,timezone:'Asia/Shanghai'}}
  revising.value=true; revisionEditing.value=true; notice.value=''
  await nextTick(); document.getElementById('revision-raw')?.focus()
}
async function previewRevision() {
  if(!selected.value)return
  await run(async()=>{
    const result=await sendPreview<{proposal:RevisionProposal;revision:number}>(`/api/records/${selected.value!.id}/revision-proposals`,{...replacement.value,expected_revision:revision.value,replaces_proposal_id:proposal.value?.kind==='record_revision' && pending.value ? proposal.value.id : null})
    proposal.value=result.proposal; revision.value=result.revision; revisionEditing.value=false
    await nextTick(); document.getElementById('revision-preview-title')?.focus()
  })
}
async function confirmRevision() {
  if(!canConfirm.value || !revisionOption.value || !proposal.value || !selected.value)return
  const reviewed=revisionOption.value, current=proposal.value, previous=selected.value.id
  await run(async()=>{
    const result=await sendConfirm<ConfirmRevisionResult>(`/api/proposals/${current.id}/confirm`,{option_id:reviewed.option_id,payload_digest:reviewed.payload_digest,expected_revision:current.base_revision})
    selected.value=result.record; proposal.value=null; revising.value=false; editing.value=true; fact.value=emptyFact(result.record.raw_text,result.record.occurred_on)
    replacementDrafts.delete(previous); drafts.delete(previous); desktopFactDrafts.delete(previous); recognition.value=null; revision.value=result.revision; offset.value=0
    notice.value='新版本已保存，旧原文保留。请重新核对新原文，任务状态保持。'
    try { await props.onSaved(result.revision); await readList(); await readDetail(result.record.id) }
    catch { error.value='新版本已保存，但读取失败，请重新读取；不用再次确认修改。' }
    await focusDetail()
  })
}
async function previewFact() {
  if (!selected.value) return
  notice.value = ''; keepDraft()
  await run(async () => {
    const result = await sendPreview<{ proposal: RecordProposal; revision: number }>(`/api/records/${selected.value!.id}/proposals`, { fact: fact.value, expected_revision: revision.value, replaces_proposal_id: pending.value ? proposal.value!.id : null })
    proposal.value = result.proposal; revision.value = result.revision; fact.value = { ...result.proposal.options[0]!.changes.fact }; editing.value = false
    await nextTick(); document.getElementById('record-preview-title')?.focus()
  })
}
async function rejectFact() {
  if (!proposal.value) return
  const current = proposal.value
  keepDraft()
  await run(async () => {
    await sendReject(`/api/proposals/${current.id}/reject`)
    proposal.value = null; editing.value = true; revisionEditing.value=true; notice.value = current.kind==='record_revision' ? '已放弃原文修改预览，旧原文和用时保持，修改草稿保留。' : '已放弃核对预览，原文和填写内容保留，任务没有改变。'
  })
}
async function confirmFact() {
  if (!canConfirm.value || !option.value || !selected.value) return
  const reviewed = option.value, source = selected.value, current = proposal.value!
  await run(async () => {
    const result = await sendConfirm<ConfirmRecordResult>(`/api/proposals/${current.id}/confirm`, { option_id: reviewed.option_id, payload_digest: reviewed.payload_digest, expected_revision: current.base_revision })
    selected.value = { ...source, analysis_status: 'analyzed', goal_id: reviewed.changes.fact.goal_id, task_id: reviewed.changes.fact.task_id, confirmed_fact: { ...reviewed.changes.fact, id: result.fact_id, record_id: source.id, confirmed_action_id: result.action_id, valid: 1, goal_title: reviewed.impact.goal_title, task_title: reviewed.impact.task_title } }
    proposal.value = null; drafts.delete(source.id); desktopFactDrafts.delete(source.id); revision.value = result.revision
    notice.value = '事实已确认并保存在本机。'
    try { await props.onSaved(result.revision); await readList(); await readDetail(source.id) }
    catch { error.value = '事实已确认，但读取失败，请重新读取；不用再次确认。' }
    await focusDetail()
  })
}

// 用户已经在可编辑表单中核对字段：一次点击串行复用既有预览与确认契约。
// 任一步失败都由原 commandSender 保留同一请求；已知预览仍可按原身份重试。
async function saveFact() {
  if (busy.value) return
  if (editing.value || !option.value) await previewFact()
  if (canConfirm.value && option.value) await confirmFact()
}
</script>

<template>
  <div class="record-workspace">
  <div hidden v-html="contract"></div>
  <div class="page-heading record-heading"><div><h1>成长记录</h1><p class="muted">先保存记录，再按需补充用时和目标。</p></div><button class="text-button" :disabled="busy" @click="reload">重新读取</button></div>
  <p v-if="error" class="feedback error" role="alert">{{ error }}</p>
  <p v-if="notice" class="feedback success" role="status">{{ notice }}</p>
  <p v-if="busy && !loaded" class="muted" role="status">正在读取记录…</p>
  <nav v-if="!selected" class="record-tabs" aria-label="成长记录视图"><button :aria-pressed="tab==='records'" :class="{ active:tab==='records' }" :disabled="busy" @click="showTab('records')">记录</button><button :aria-pressed="tab==='pending'" :class="{ active:tab==='pending' }" :disabled="busy" @click="showTab('pending')">待补充</button><button :aria-pressed="tab==='progress'" :class="{ active:tab==='progress' }" :disabled="busy" @click="showTab('progress')">实际用时</button></nav>
  <div v-if="progressVisited" v-show="!selected && tab==='progress'"><RecordProgress :active="active && !selected && tab==='progress'" :revision="revision" :plans="plans" @open="openRecord" /></div>
  <template v-if="!selected && tab!=='progress'">
    <section v-if="tab==='records'" class="record-compose" aria-label="写下原文">
      <form @submit.prevent="saveRaw">
        <label for="record-raw">今天做了什么？<textarea id="record-raw" v-model="raw" rows="3" maxlength="10000" required :disabled="rawLocked" placeholder="例如：今天做了两小时头发建模，曲线还没弄好。" /></label>
        <div class="record-compose-actions"><label for="record-date">发生日期<input id="record-date" v-model="occurred" type="date" :disabled="rawLocked"><span class="muted small">不确定可以留空</span></label><button class="primary" type="submit" :disabled="busy || !loaded || !raw.trim()">{{ busy ? '正在保存…' : pendingSave ? '重试同一次保存' : '保存记录' }}</button></div>
        <p class="muted small record-note">先保留原文；本机会建议明确的日期、用时与关联。补充保存不再经过重复确认页。</p>
      </form>
    </section>
    <section class="record-history" aria-label="记录历史">
      <div class="section-heading"><h2 :id="tab==='pending' ? 'record-pending-title' : 'record-history-title'" tabindex="-1">{{ tab==='pending' ? '待补充记录' : '最近记录' }}</h2><span v-if="listTab===tab" class="muted small">{{ total }} 条</span></div>
      <p v-if="tab==='pending'" class="muted small">这里是已保存但尚未核对用时与关联的记录。需要时再补充；原文已经保存，可以离开。</p>
      <p v-if="listTab!==tab" class="muted record-empty" role="status">当前列表尚未读取，请重新读取。</p>
      <template v-else>
      <p v-if="loaded && !items.length" class="muted record-empty">{{ tab==='pending' ? '暂时没有待补充内容。' : '还没有记录，写下第一条就好。' }}</p>
      <button v-for="item in items" :key="item.id" class="record-row" :data-record-id="item.id" :disabled="busy" @click="openRecord(item.id)"><span class="record-row-text"><strong>{{ item.confirmed_fact?.statement ?? item.raw_text }}</strong><small>{{ (item.confirmed_fact ? item.confirmed_fact.occurred_on : item.occurred_on) ?? '发生日期未知' }}<template v-if="item.confirmed_fact"> · {{ durationName(item.confirmed_fact.duration_minutes) }}</template></small></span><span class="record-label" :class="{ checked: !!item.confirmed_fact }">{{ analysisLabel(item) }}</span></button>
      <nav v-if="total > 7" class="record-pagination" aria-label="记录分页"><button :disabled="busy || offset===0" @click="turnPage(-1)">上一页</button><span>第 {{ Math.floor(offset/7)+1 }} / {{ Math.ceil(total/7) }} 页</span><button :disabled="busy || offset+7>=total" @click="turnPage(1)">下一页</button></nav>
      </template>
    </section>
  </template>
  <section v-if="selected" class="record-detail" aria-label="记录详情">
    <button class="text-button back-button" :disabled="busy || pending" @click="back">← 返回记录</button>
    <button v-if="onBack && selected" class="text-button back-button" :disabled="busy || pending" @click="onBack">← 返回搜索</button>
    <h2 id="record-detail-title" tabindex="-1">{{ selected.superseded_by_id ? '历史原文（已替代）' : revising ? '修改原文' : selected.confirmed_fact ? '已保存的记录' : '补充用时与关联' }}</h2>
    <details class="record-original"><summary>原文 · {{ selected.occurred_on ?? '发生日期未知' }}</summary><p>{{ selected.raw_text }}</p><div class="record-version-links"><button v-if="selected.supersedes_record_id" class="text-button" :disabled="busy || pending" @click="openRecord(selected.supersedes_record_id)">查看上一版原文</button><button v-if="selected.superseded_by_id" class="text-button" :disabled="busy || pending" @click="openRecord(selected.superseded_by_id)">查看下一版原文</button><button v-if="!selected.superseded_by_id && !revising" class="text-button" :disabled="busy || pending" @click="startRevision">修改原文</button></div></details>

    <template v-if="revising">
      <form v-if="revisionEditing" class="record-review" @submit.prevent="previewRevision"><label for="revision-raw">新原文<textarea id="revision-raw" v-model="replacement.raw_text" rows="3" maxlength="10000" required :disabled="busy" /></label><label for="revision-date">发生日期<input id="revision-date" type="date" :value="replacement.occurred_on ?? ''" :disabled="busy" @input="replacement.occurred_on=($event.target as HTMLInputElement).value || null"></label><p class="muted small">旧原文保留。确认修改后，旧事实退出统计，新原文需重新核对。</p><div class="record-review-actions"><button class="primary" type="submit" :disabled="busy || !replacement.raw_text.trim()">预览原文修改</button><button v-if="pending" type="button" :disabled="busy" @click="rejectFact">放弃原文修改预览</button><button v-else type="button" :disabled="busy" @click="revising=false">返回核对</button></div></form>
      <section v-else-if="revisionOption" class="revision-preview" aria-label="原文修改预览"><h3 id="revision-preview-title" tabindex="-1">核对原文修改</h3><div class="revision-comparison"><section><h4>原版本 · {{ revisionOption.impact.previous.occurred_on ?? '日期未知' }}</h4><p>{{ revisionOption.impact.previous.raw_text }}</p></section><section><h4>新版本 · {{ revisionOption.changes.replacement.occurred_on || '日期未知' }}</h4><p>{{ revisionOption.changes.replacement.raw_text }}</p></section></div><p v-if="revisionOption.impact.previous_fact?.valid" class="revision-impact">旧事实的{{ durationName(revisionOption.impact.previous_fact.duration_minutes) }}将退出统计；新原文重新核对后才计入。</p><p v-else class="muted small">旧原文尚未确认事实，不影响已记录用时。</p><p class="muted small">旧原文与事实仍可查。当前任务状态、估时、预算和计划保持。</p><p v-if="!canConfirm" class="inline-error">预览已过期或数据已变化，请重新读取后核对。</p><div class="record-review-actions"><button class="primary" :disabled="busy || !canConfirm" @click="confirmRevision">确认修改并保存新版本</button><button :disabled="busy" @click="revisionEditing=true">继续修改</button><button class="text-button" :disabled="busy" @click="rejectFact">放弃原文修改预览</button></div></section>
    </template>
    <template v-else-if="selected.confirmed_fact">
      <p class="record-statement">{{ selected.confirmed_fact.statement }}</p>
      <dl class="record-facts"><dt>发生日期</dt><dd>{{ selected.confirmed_fact.occurred_on ?? '未知' }}</dd><dt>实际用时</dt><dd>{{ durationName(selected.confirmed_fact.duration_minutes) }}</dd><dt>关联目标</dt><dd>{{ selected.confirmed_fact.goal_title ?? '未关联' }}</dd><dt>关联任务</dt><dd>{{ selected.confirmed_fact.task_title ?? '未关联' }}</dd><dt>本次任务操作</dt><dd>{{ selected.confirmed_fact.task_status === 'keep' ? '保持原状态' : statusName(selected.confirmed_fact.task_status) }}</dd></dl>
      <p class="muted small record-note">保留确认时的事实，当前任务状态可在目标中查看。</p>
      <p v-if="!selected.confirmed_fact.valid" class="muted small">这组旧事实已退出统计，保留用于核对来源。</p>
      <button v-if="selected.confirmed_fact.valid && !selected.superseded_by_id" class="text-button" :disabled="busy || pending" @click="emit('openMemory', selected.id)">整理记忆</button>
    </template>
    <p v-else-if="selected.superseded_by_id" class="muted">这是已替代的原文，请到下一版核对。</p>
    <template v-else>
      <form v-if="editing" class="record-review" @submit.prevent="saveFact">
        <div v-if="aiFacts.length" class="ai-facts">
          <p class="muted small">在线候选（未采用，共 {{ aiFacts.length }} 条）</p>
          <ul>
            <li v-for="(one, index) in aiFacts" :key="index">
              <span>{{ one.statement }}</span>
              <button type="button" class="text-button" :disabled="busy || pending" @click="adoptAiFact(one)">采用这条</button>
            </li>
          </ul>
        </div>
        <details class="record-recognition-tools"><summary>识别工具与依据（可选）<span v-if="analysisRequest?.effective_state==='queued'"> · 识别尚未结束</span></summary>
        <div class="recognition-actions"><p class="muted small">补充确定的内容，也可以先用本地规则识别。</p><button type="button" :disabled="busy || pending" @click="recognize">{{ recognizeLabel }}</button><button v-if="selected" type="button" class="text-button" :disabled="busy || pending" @click="emit('askAi', { id: selected.id, text: selected.raw_text })">让 AI 核对这条原文</button></div>
        <div v-if="analysisRequest" class="analysis-recovery" aria-label="识别恢复状态"><p class="muted small" role="status">{{ analysisRequest.error_message ?? (analysisRequest.effective_state==='queued' ? '上次识别尚未结束，请继续识别；也可以直接手动核对。' : '本地建议已保存，可直接修改下方字段并保存；手动填写优先。') }}</p><button v-if="analysisRequest.usable" type="button" class="text-button" :disabled="busy || pending" @click="adoptSuggestion">采用已有建议</button></div>
        <details v-if="recognition" class="recognition-notes"><summary>识别依据与待核对项</summary><p class="muted small">本地规则处理，未发送在线服务；手动修改优先。</p><ul><li v-for="item in recognition.evidence" :key="item.field+item.text">原文：{{ item.text }}</li><li v-for="warning in recognition.warnings" :key="warning">{{ warning }}</li></ul></details>
        </details>
        <details class="record-description"><summary>修改记录描述（可选）</summary><label for="record-statement">记录描述<textarea id="record-statement" v-model="fact.statement" rows="3" maxlength="10000" required :disabled="busy" @input="mark('statement')" /></label></details>
        <div class="record-fields">
          <label for="record-fact-date">发生日期<input id="record-fact-date" type="date" :value="fact.occurred_on ?? ''" :disabled="busy" @input="setFactDate"></label>
          <label for="record-duration">实际用时（分钟）<input id="record-duration" type="number" min="0" max="1440" step="1" :value="fact.duration_minutes ?? ''" :disabled="busy" placeholder="未记录可留空" @input="setMinutes"><small class="muted">这里只记实际投入，不从计划估时推算。</small></label>
        </div>
        <details class="record-associations"><summary>关联目标与任务（可选）<span class="muted"> · {{ goalPlan?.goal.title ?? '未关联' }}</span></summary><div class="record-fields">
          <label for="record-goal">关联目标<select id="record-goal" v-model="fact.goal_id" :disabled="busy" @change="chooseGoal"><option :value="null">不关联目标</option><option v-if="fact.goal_id && !goalPlan" :value="fact.goal_id" disabled>原关联已不可用，请重新选择</option><option v-for="plan in plans" :key="plan.goal.id" :value="plan.goal.id">{{ plan.goal.title }}</option></select></label>
          <div><label v-if="goalPlan && fact.occurred_on" class="record-task-filter"><input v-model="taskDateOnly" type="checkbox" :disabled="busy">只看记录当天的任务（{{ fact.occurred_on }}）</label><label for="record-task">关联任务<select id="record-task" v-model="fact.task_id" :disabled="busy || !goalPlan" @change="chooseTask"><option :value="null">不关联任务</option><option v-if="fact.task_id && !currentTask" :value="fact.task_id" disabled>原任务已不可用，请重新选择</option><option v-for="task in visibleTasks" :key="task.id" :value="task.id">{{ taskOptionLabel(task) }}</option></select></label><p v-if="goalPlan && !visibleTasks.length" class="muted small">这天没有对应任务，可取消日期筛选查看全部任务。</p></div>
        </div></details>
        <template v-if="currentTask"><label for="record-task-status">保存时同时更新任务<select id="record-task-status" v-model="fact.task_status" :disabled="busy" @change="mark('task_status')"><option value="keep">保持原状态（{{ statusName(currentTask.status) }}）</option><option value="in_progress" :disabled="goalPlan?.goal.status!=='active' || currentTask.status==='done'">标为进行中</option><option value="done" :disabled="goalPlan?.goal.status!=='active'">标为已完成</option></select></label><p class="muted small">{{ taskOptionLabel(currentTask) }}。更新的是整项任务，保存前请核对。</p></template>
        <div class="record-review-actions"><button class="primary" type="submit" :disabled="busy || !fact.statement.trim()">{{ busy ? '正在保存…' : fact.task_status==='done' ? '保存并标记任务完成' : fact.task_status==='in_progress' ? '保存并标记任务进行中' : '保存核对' }}</button><button v-if="pending" type="button" :disabled="busy" @click="rejectFact">放弃核对预览</button></div>
      </form>
      <section v-else-if="option" class="record-preview" aria-label="事实核对预览"><h3 id="record-preview-title" tabindex="-1">这次保存尚未完成</h3><p class="record-statement">{{ option.changes.fact.statement }}</p><dl class="record-facts"><dt>发生日期</dt><dd>{{ option.changes.fact.occurred_on ?? '未知' }}</dd><dt>实际用时</dt><dd>{{ durationName(option.changes.fact.duration_minutes) }}</dd><dt>关联目标</dt><dd>{{ option.impact.goal_title ?? '未关联' }}</dd><dt>关联任务</dt><dd>{{ option.impact.task_title ?? '未关联' }}</dd><dt>任务状态</dt><dd>{{ option.impact.task_status_before===option.impact.task_status_after ? '保持'+statusName(option.impact.task_status_before) : statusName(option.impact.task_status_before)+' → '+statusName(option.impact.task_status_after) }}</dd></dl><p class="muted small">实际用时单独保存，任务估时、预算和安排保持。目标达成仍需另外验收。</p><p v-if="!canConfirm" class="inline-error">预览已过期或数据已变化，请重新读取，再修改并重新生成。</p><div class="record-review-actions"><button class="primary" :disabled="busy || !canConfirm" @click="confirmFact">重试保存核对</button><button :disabled="busy" @click="editing=true">修改核对</button><button class="text-button" :disabled="busy" @click="rejectFact">放弃核对预览</button></div></section>
    </template>
  </section>
  </div>
</template>

<style scoped>
.record-heading { margin-bottom:24px; }
.record-tabs { display:flex;gap:8px;margin:0 0 24px; }.record-tabs button { border-color:transparent; }.record-tabs button.active { background:var(--accent-soft);border-color:var(--accent);color:var(--accent); }
.record-tabs { flex-wrap:wrap; }
.analysis-recovery { margin:0 0 20px; }.analysis-recovery p { margin:0 0 8px; }
.record-version-links { display:flex;gap:16px;flex-wrap:wrap;margin:-8px 0 24px; }
.recognition-actions { display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:16px; }.recognition-actions p { margin:0; }.recognition-actions button { white-space:nowrap;font-size:13px; }
.recognition-notes { margin:0 0 24px;font-size:13px; }.recognition-notes summary { color:var(--muted);font-weight:400; }.recognition-notes p { margin:12px 0 0; }.recognition-notes ul { padding-left:20px; }
.revision-comparison { display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:24px;margin:20px 0; }.revision-comparison h4 { font-size:13px;color:var(--muted);margin:0 0 12px; }.revision-comparison p { white-space:pre-wrap;overflow-wrap:anywhere;max-height:320px;overflow-y:auto; }.revision-impact { font-size:14px; }
.record-compose,.record-history,.record-detail { background:var(--surface);padding:24px 32px;border-radius:12px;max-width:1000px; }
.record-compose { margin-bottom:24px; }
.record-compose form { margin:0; }
.record-compose-actions { display:flex;align-items:flex-end;justify-content:space-between;gap:24px; }
.record-compose-actions label { margin:0;max-width:220px; }
.record-compose-actions button { flex:0 0 auto; }
.record-note { margin:20px 0 0; }
.record-history .section-heading { padding-bottom:16px; }
.record-row { display:flex;width:100%;justify-content:space-between;align-items:center;gap:24px;padding:18px 0;border:0;border-bottom:1px solid var(--line);border-radius:0;text-align:left; }
.record-row:hover:not(:disabled) { background:var(--accent-soft);border-color:var(--line); }
.record-row-text { min-width:0;flex:1; }
.record-row strong { display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere;font-size:14px;font-weight:600; }
.record-row small { display:block;color:var(--muted);margin-top:6px;font-size:13px; }
.record-label { font-size:13px;color:var(--muted);white-space:nowrap; }
.record-label.checked { color:var(--positive); }
.record-empty { padding:20px 0 0;margin:0; }
.record-pagination { display:flex;justify-content:flex-end;align-items:center;gap:16px;margin-top:24px;font-size:13px; }
.record-original { padding:12px 0 16px;border-bottom:1px solid var(--line);font-size:14px;margin-bottom:24px; }
.record-original summary { color:var(--muted);font-weight:400; }
.record-original p { white-space:pre-wrap;overflow-wrap:anywhere;max-width:72ch;margin:12px 0 0;max-height:380px;overflow-y:auto; }
.record-review { margin:0; }
.record-fields { display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px 24px;margin-bottom:24px; }
.record-fields label { margin:0;min-width:0; }
.record-review select { font:inherit;width:100%;min-width:0;min-height:44px;border:1px solid #acb9ca;border-radius:6px;padding:10px 12px;color:var(--ink);background:var(--surface); }
.record-review select:focus-visible { outline:3px solid #4d83cc;outline-offset:3px; }
.record-review select:disabled { background:var(--canvas); }
.record-review-actions { display:flex;flex-wrap:wrap;gap:12px;margin-top:24px;padding-top:20px;border-top:1px solid var(--line); }
.record-statement { white-space:pre-wrap;overflow-wrap:anywhere;max-width:72ch; }
.record-facts { display:grid;grid-template-columns:100px minmax(0,1fr);gap:12px 24px;margin:24px 0; }
.record-facts dt { color:var(--muted);font-size:14px; }
.record-facts dd { margin:0;overflow-wrap:anywhere; }
@media(max-width:760px) { .record-compose,.record-history,.record-detail { padding:20px; }.record-fields { grid-template-columns:minmax(0,1fr); }.record-compose-actions { align-items:stretch;flex-direction:column;gap:16px; }.record-compose-actions button { align-self:flex-end; }.record-compose-actions label { max-width:none; }.record-row { gap:12px; }.record-pagination { justify-content:space-between;gap:8px; }.record-facts { grid-template-columns:88px minmax(0,1fr);gap:12px; } }
@media(max-width:760px) { .revision-comparison { grid-template-columns:minmax(0,1fr);gap:12px; }.recognition-actions { align-items:flex-start;flex-direction:column; } }
</style>
