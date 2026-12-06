<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, ApiError, commandSender } from '../api'
import MemoryContextPanel from './MemoryContextPanel.vue'
import type { RecordDetail } from '../record-api'
import type {
  MemoryCandidates, MemoryConfirmResult, MemoryDefinition, MemoryDetail, MemoryKind, MemoryList,
  MemoryListState, MemoryProposal, MemoryProposalRef, MemoryProposalView, MemoryScope, MemorySummary,
} from '../memory-api'
import {
  MEMORY_CONTEXT_MAX, MEMORY_CONTENT_MAX, MEMORY_MISUNDERSTANDING_MAX, MEMORY_PAGE_SIZE,
  blockedText, contentText, contextText, errorText, kindLabel, operationLabel, reasonText, scopeLabel, stateLabel,
} from '../memory-api'

// 契约第 38 条：本组件自管 API / 候选 / 列表 / 详情 / 预览 / 来源守卫 / 幂等 pending attempt。
const props = defineProps<{
  active: boolean
  revision: number
  sourceRecordId: string | null
  onSaved: () => Promise<void>
  onBack: () => void
}>()
const emit = defineEmits<{ busy: [boolean]; preview: [boolean]; draft: [boolean] }>()

const heading = '<!-- THESIS: 记录核对后按需整理记忆，设置里查看与维护。 OWN-WORLD: 沿用 A 白色工作面、蓝色操作与分隔行。 STORY: 原句候选默认不选，选类别范围并修改，预览后亲自核对再确认；修改留版本，删除清文本。 FIRST VIEWPORT: 紧凑列表与候选表单，七条分页。 FORM: 既有控件的局部扩展，无新概念。 -->'

const send = commandSender()
const mode = ref<'list' | 'candidate' | 'detail' | 'source' | 'context'>('list')
const busy = ref(false), error = ref(''), notice = ref('')
const contextVisited = ref(false), contextBusy = ref(false)
const uiBusy = computed(() => busy.value || contextBusy.value)

const listState = ref<MemoryListState>('confirmed')
const memoryList = ref<MemoryList | null>(null), listOffset = ref(0)
const detail = ref<MemoryDetail | null>(null), versionsOffset = ref(0)
const candidates = ref<MemoryCandidates | null>(null), candidateRecordId = ref<string | null>(null)
const sourceRecord = ref<RecordDetail | null>(null), sourceError = ref(''), sourceTarget = ref<string | null>(null)
const sourceReturn = ref<'candidate' | 'detail' | 'list' | 'context'>('list')
const sourceGuardIds = ref<string[]>([])
const sourceReadIds = new Map<string, string>()
let sourceReadSequence = 0
const sourceChanged = ref(false)
type SourceGuardEvent = { record_id: string; read_id: string }

// GET /api/proposals/{id} 返回 {proposal, revision} 包装；previewReceipt 是 POST 回执。
const preview = ref<MemoryProposal | null>(null), previewReceipt = ref<string | null>(null)
const previewOrigin = ref<'candidate' | 'detail'>('candidate')
const proposalStale = ref(false), detailStale = ref(false), listStale = ref(false), reviewed = ref(false)
const savedReceipt = ref<MemoryConfirmResult | null>(null)
// 未确定写入：保留完整 path/body 与同一请求键，查明结果前不解除（kind 决定成功后的收尾）。
const pendingAttempt = ref<{ kind: 'preview' | 'confirm'; path: string; body: unknown } | null>(null)

// 候选草稿：类别与范围必须用户明确选择，默认不选、内容默认取原句。
const draftKind = ref<MemoryKind | ''>(''), draftScope = ref<MemoryScope | ''>('')
const draftContent = ref(''), draftContext = ref(''), draftOriginal = ref(''), candidateTouched = ref(false)

const activeId = computed(() => (preview.value ? preview.value.id : previewReceipt.value))
const previewOption = computed(() => preview.value?.options[0] ?? null)
const sourceGoalId = computed(() => candidates.value?.source?.goal_id ?? detail.value?.memory.source?.goal_id ?? null)
const sourceGoalTitle = computed(() => candidates.value?.source?.goal_title ?? detail.value?.memory.source?.goal_title ?? null)
const sourceDigest = computed(() => candidates.value?.source?.source_digest ?? detail.value?.memory.source?.source_digest ?? null)
const sourceFactId = computed(() => candidates.value?.source?.fact_id ?? detail.value?.memory.source?.fact_id ?? null)
const guardBlocked = computed(() => {
  const recordId = previewOption.value?.changes.source?.record_id ?? candidates.value?.source?.record_id ?? detail.value?.memory.source?.record_id
  return !!recordId && sourceGuardIds.value.includes(recordId)
})
const draftActive = computed(() => candidateTouched.value || !!activeId.value || !!pendingAttempt.value)
// 未确定写入与「已保存但读回失败」都锁后续写；前者还锁导航。
const writeLocked = computed(() => !!pendingAttempt.value || !!savedReceipt.value)
const contextActive = computed(() => props.active && mode.value === 'context' && !writeLocked.value && !activeId.value)
const listCounts = computed(() => memoryList.value?.counts ?? { confirmed: 0, needs_review: 0, deleted: 0 })
const pageOf = (offset: number) => Math.floor(offset / MEMORY_PAGE_SIZE)

const draftError = computed(() => {
  const content = draftContent.value.trim()
  if (!draftKind.value) return '请选择记忆类别。'
  if (!draftScope.value) return '请选择适用范围。'
  if (!content) return '请填写记忆内容。'
  if (Array.from(content).length > MEMORY_CONTENT_MAX) return `记忆内容最多 ${MEMORY_CONTENT_MAX} 字。`
  if (draftKind.value === 'goal_background' && draftScope.value !== 'goal') return '目标背景必须绑定目标。'
  if (draftScope.value === 'goal' && !sourceGoalId.value) return '这条来源没有关联目标，不能选择「仅这个目标」。'
  const context = draftContext.value.trim()
  if (draftKind.value === 'contextual_correction') {
    if (!context) return '有语境纠错必须填写触发语境。'
    if (Array.from(context).length > MEMORY_CONTEXT_MAX) return `语境最多 ${MEMORY_CONTEXT_MAX} 字。`
    if (!draftOriginal.value.trim()) return '请亲自填写这条纠错对应的原误解。'
    if (Array.from(draftOriginal.value.trim()).length > MEMORY_MISUNDERSTANDING_MAX) return `原误解最多 ${MEMORY_MISUNDERSTANDING_MAX} 字。`
  }
  return ''
})
const definition = computed<MemoryDefinition>(() => ({
  kind: draftKind.value as MemoryKind,
  content: draftContent.value.trim(),
  scope: draftScope.value as MemoryScope,
  goal_id: draftScope.value === 'goal' ? sourceGoalId.value : null,
  context: draftKind.value === 'contextual_correction' ? draftContext.value.trim() : null,
  original_misunderstanding: draftKind.value === 'contextual_correction' ? draftOriginal.value.trim() : null,
}))
// 采用/修改受来源守卫约束；删除不受传输失败限制，但仍要人工核对。
const confirmBlocked = computed(() => {
  const option = previewOption.value
  if (!option || preview.value?.state !== 'pending' || Date.parse(preview.value.expires_at) <= Date.now()) return true
  if (proposalStale.value || reviewed.value === false) return true
  if (['adopt', 'update', 'enable'].includes(option.changes.operation) && guardBlocked.value) return true
  return false
})

async function run(action: () => Promise<void>) {
  if (uiBusy.value) return
  busy.value = true; error.value = ''
  try { await action() } catch (cause) { error.value = errorText(cause) }
  finally { busy.value = false }
}
watch(uiBusy, value => emit('busy', value), { immediate: true })
watch(() => !!activeId.value, value => emit('preview', value), { immediate: true })
watch(draftActive, value => emit('draft', value), { immediate: true })

function touch() { candidateTouched.value = true; notice.value = '' }
function syncDefinitionFrom(memory: { kind: MemoryKind; scope: MemoryScope; content: string | null; context: string | null; original_misunderstanding?: string | null }) {
  draftKind.value = memory.kind; draftScope.value = memory.scope
  draftContent.value = memory.content ?? ''; draftContext.value = memory.context ?? ''
  draftOriginal.value = memory.original_misunderstanding ?? ''
}
function resetDraft() {
  draftKind.value = ''; draftScope.value = ''
  draftContent.value = candidates.value?.seed ?? ''
  draftContext.value = ''; draftOriginal.value = ''; candidateTouched.value = false
}
function addGuard(recordId: string, readId: string) {
  sourceReadIds.set(recordId, readId)
  if (!sourceGuardIds.value.includes(recordId)) sourceGuardIds.value = [...sourceGuardIds.value, recordId]
}
function clearGuard(recordId: string, readId: string) {
  if (sourceReadIds.get(recordId) !== readId) return
  sourceGuardIds.value = sourceGuardIds.value.filter(id => id !== recordId)
}
function addSharedGuard(value: SourceGuardEvent) { addGuard(value.record_id, value.read_id); reviewed.value = false }
function clearSharedGuard(value: SourceGuardEvent) { clearGuard(value.record_id, value.read_id) }
function memoryState(memory: MemorySummary) {
  if (memory.effective_state === 'deleted') return '已删除'
  const source = memory.effective_state === 'confirmed' ? '来源有效' : '需复核'
  return memory.disabled ? `${source} · 已停用，不参与上下文` : source
}
const disabledText = (value: boolean | null | undefined) => value == null ? '原预览未记录' : value ? '已停用' : '未停用'
function openContext() {
  if (uiBusy.value || navigationBlocked()) return
  contextVisited.value = true; mode.value = 'context'; notice.value = ''; error.value = ''
}

// 有未确定写入或有预览时不许静默离开：必须先查明结果或明确放弃预览。
function navigationBlocked(allowDraft = false): boolean {
  if (pendingAttempt.value) {
    notice.value = '有结果未确定的写入：请先用「重试同一次保存」查明结果，查明前不能离开或丢弃。'
    return true
  }
  if (activeId.value) {
    notice.value = '还有一次预览没有处理：请先确认，或明确「放弃这次预览」后再离开。'
    return true
  }
  if (savedReceipt.value) {
    notice.value = '操作已保存，请先重新读取结果再离开。'; return true
  }
  if (candidateTouched.value && !allowDraft) {
    notice.value = '当前手写草稿已保留，请先明确放弃草稿再切换视图。'; return true
  }
  return false
}
function goBackToList(force = false) {
  if (!force && uiBusy.value) return
  if (!force && navigationBlocked()) return
  mode.value = 'list'; detail.value = null; candidates.value = null; sourceRecord.value = null; sourceError.value = ''
}
async function openDetail(memoryId: string) {
  if (uiBusy.value || navigationBlocked()) return
  await run(async () => {
    mode.value = 'detail'; versionsOffset.value = 0
    await loadDetail(memoryId)
    candidates.value = null
    if (detail.value) { syncDefinitionFrom(detail.value.memory); candidateTouched.value = false }
  })
}
function exitAll() {
  if (uiBusy.value || navigationBlocked(true)) return
  candidateTouched.value = false; reviewed.value = false
  props.onBack()
}

async function loadList(offset = listOffset.value) {
  const result = await api<MemoryList>(`/api/memories?state=${listState.value}&limit=${MEMORY_PAGE_SIZE}&offset=${offset}`)
  memoryList.value = result; listOffset.value = offset; listStale.value = false
}
async function loadDetail(memoryId: string, offset = versionsOffset.value) {
  const result = await api<MemoryDetail>(`/api/memories/${memoryId}?limit=${MEMORY_PAGE_SIZE}&offset=${offset}`)
  detail.value = result; versionsOffset.value = offset; detailStale.value = false
  // 不在此清 savedReceipt：只有 onSaved 与对应数据读回都成功才解除。
}
async function loadCandidates(recordId: string, keepDraft = false) {
  const result = await api<MemoryCandidates>(`/api/records/${recordId}/memory-candidates`)
  candidates.value = result; candidateRecordId.value = recordId
  if (!keepDraft) resetDraft()
}

function openSource(recordId: string) {
  if (uiBusy.value) return
  if (mode.value !== 'source') sourceReturn.value = mode.value
  reviewed.value = false
  sourceTarget.value = recordId
  const readId = crypto.randomUUID(), sequence = ++sourceReadSequence
  const expectedFact = sourceFactId.value, expectedDigest = sourceDigest.value
  const expectedRevision = candidates.value?.revision ?? detail.value?.revision ?? memoryList.value?.revision ?? props.revision
  const parentRevision = props.revision
  addGuard(recordId, readId)
  const current = () => sequence === sourceReadSequence && sourceReadIds.get(recordId) === readId && props.active && props.revision === parentRevision && mode.value === 'source' && sourceTarget.value === recordId
  void run(async () => {
    mode.value = 'source'
    sourceRecord.value = null; sourceError.value = ''; sourceChanged.value = false
    let changed = false
    try {
      const record = await api<RecordDetail>(`/api/records/${recordId}`)
      const checked = await api<MemoryCandidates>(`/api/records/${recordId}/memory-candidates`)
      if (!current()) return
      // Compare the captured row, including nulls, rather than another row's live computed source.
      changed = record.record.id !== recordId || (record.record.confirmed_fact?.id ?? null) !== expectedFact ||
        (checked.source?.record_id ?? null) !== recordId || (checked.source?.fact_id ?? null) !== expectedFact ||
        (checked.source?.source_digest ?? null) !== expectedDigest || checked.revision !== record.revision ||
        checked.revision !== expectedRevision
      if (changed) throw new Error('来源或当前依据已变化，请重新读取记忆后核对。')
      sourceRecord.value = record
      clearGuard(recordId, readId)
    } catch (cause) {
      if (!current()) return
      sourceChanged.value = changed
      sourceError.value = errorText(cause, '本机来源暂时无法读取。')
      if (changed) { detailStale.value = true; if (activeId.value) proposalStale.value = true }
    }
  })
}
function closeSource() {
  ++sourceReadSequence
  mode.value = sourceReturn.value
  sourceRecord.value = null; sourceError.value = ''
}

async function readList() { await run(() => loadList(0)) }
function turnList(step: number) { void run(() => loadList(Math.max(0, listOffset.value + step * MEMORY_PAGE_SIZE))) }
function selectState(state: MemoryListState) { listState.value = state; memoryList.value = null; void run(() => loadList(0)) }
function turnVersions(step: number) {
  const memoryId = detail.value?.memory.id
  if (!memoryId) return
  void run(() => loadDetail(memoryId, Math.max(0, versionsOffset.value + step * MEMORY_PAGE_SIZE)))
}
async function readCandidates() {
  if (!props.sourceRecordId) return
  await run(() => loadCandidates(props.sourceRecordId as string, candidateTouched.value))
}

// 重新激活 / 窗口聚焦：读当前材料并保留手写草稿；发现依据变化就把旧预览 / 详情标陈旧。
async function refreshCurrent() {
  // run() already owns busy; a second busy guard would drop focus/activation reads.
  if (pendingAttempt.value) return
  if (mode.value === 'candidate' && props.sourceRecordId) {
    const before = candidates.value?.revision
    try {
      await loadCandidates(props.sourceRecordId, candidateTouched.value)
      if (before !== undefined && candidates.value && candidates.value.revision !== before && activeId.value) proposalStale.value = true
    } catch { if (activeId.value) proposalStale.value = true }
  } else if (mode.value === 'detail' && detail.value) {
    const id = detail.value.memory.id, beforeBasis = detail.value.memory.basis_digest
    try {
      await loadDetail(id, versionsOffset.value)
      if (detail.value && (detail.value.memory.basis_digest !== beforeBasis ||
          (preview.value && detail.value.revision !== preview.value.base_revision))) {
        if (activeId.value) proposalStale.value = true
        if (!candidateTouched.value) syncDefinitionFrom(detail.value.memory)
      }
    } catch { detailStale.value = true; if (activeId.value) proposalStale.value = true }
  } else if (mode.value === 'list' && memoryList.value) {
    try { await loadList(listOffset.value) } catch { listStale.value = true }
  }
}
let focusHandler: (() => void) | undefined
onMounted(() => {
  focusHandler = () => { if (props.active && mode.value !== 'context') void run(refreshCurrent) }
  window.addEventListener('focus', focusHandler)
})
onBeforeUnmount(() => { ++sourceReadSequence; if (focusHandler) window.removeEventListener('focus', focusHandler) })

async function postPreview(origin: 'candidate' | 'detail', path: string, body: unknown) {
  previewOrigin.value = origin
  let ref: MemoryProposalRef
  try { ref = await send<MemoryProposalRef>(path, body) }
  catch (cause) { rememberUnknown(cause, 'preview', path, body); return }
  // POST 已成功（commandSender 已清 key）：只允许重读，绝不重新 POST 造成第二个预览。
  previewReceipt.value = ref.proposal_id
  await loadPreview(ref.proposal_id)
}
async function loadPreview(proposalId: string) {
  const result = await api<MemoryProposalView>(`/api/proposals/${proposalId}`)
  preview.value = result.proposal; previewReceipt.value = result.proposal.id
  proposalStale.value = result.proposal.state !== 'pending' || result.revision !== result.proposal.base_revision
  reviewed.value = false
}
async function retryReadPreview() {
  if (!previewReceipt.value) return
  await run(() => loadPreview(previewReceipt.value as string))
}

async function previewAdopt() {
  if (draftError.value || !candidates.value || !sourceDigest.value || guardBlocked.value || writeLocked.value || activeId.value) return
  const path = `/api/records/${candidateRecordId.value}/memory-proposals`
  const body = { expected_revision: candidates.value.revision, source_digest: sourceDigest.value, definition: definition.value }
  await run(() => postPreview('candidate', path, body))
}
async function previewUpdate() {
  const memory = detail.value?.memory
  if (draftError.value || !memory || guardBlocked.value || writeLocked.value || activeId.value) return
  const path = `/api/memories/${memory.id}/proposals`
  const body = { expected_revision: detail.value!.revision, basis_digest: memory.basis_digest, operation: 'update', definition: definition.value }
  await run(() => postPreview('detail', path, body))
}
async function previewDelete() {
  const memory = detail.value?.memory
  if (!memory || writeLocked.value || activeId.value) return
  const path = `/api/memories/${memory.id}/proposals`
  const body = { expected_revision: detail.value!.revision, basis_digest: memory.basis_digest, operation: 'delete', definition: null }
  await run(() => postPreview('detail', path, body))
}
async function previewToggle() {
  const memory = detail.value?.memory
  if (!memory || memory.kind !== 'contextual_correction' || memory.state === 'deleted' || candidateTouched.value || writeLocked.value || activeId.value) return
  if (memory.disabled && (guardBlocked.value || memory.effective_state !== 'confirmed' || !memory.source?.valid ||
      !memory.original_misunderstanding?.trim() || !memory.context?.trim() || !memory.content?.trim())) return
  const path = `/api/memories/${memory.id}/proposals`
  const body = { expected_revision: detail.value!.revision, basis_digest: memory.basis_digest, operation: memory.disabled ? 'enable' : 'disable', definition: null }
  await run(() => postPreview('detail', path, body))
}

// 只有「传输层失败（没有服务端确定答复）」才算未确定；服务端已答复的错误是确定结果，不锁。
function rememberUnknown(cause: unknown, kind: 'preview' | 'confirm', path: string, body: unknown) {
  const failure = cause as ApiError | undefined
  const code = failure && typeof failure.code === 'string' ? failure.code : ''
  if (code && code !== 'SERVICE_UNAVAILABLE') {
    if (code === 'REVISION_CONFLICT' || code === 'PROPOSAL_CONTENT_CHANGED') proposalStale.value = true
    throw cause
  }
  pendingAttempt.value = { kind, path, body }
  notice.value = '写入结果未确定：已保留填写内容与请求键。请重试同一次保存查明结果；查明前不能离开或丢弃。'
}
async function retryPending() {
  const attempt = pendingAttempt.value
  if (!attempt) return
  await run(async () => {
    let result: unknown
    try { result = await send(attempt.path, attempt.body) }
    catch (cause) {
      const failure = cause as ApiError | undefined
      const code = failure && typeof failure.code === 'string' ? failure.code : ''
      // 仍然没有服务端答复：保持未确定锁定。
      if (!code || code === 'SERVICE_UNAVAILABLE') {
        error.value = errorText(cause, '仍未查明结果，请再次重试同一次保存。')
        return
      }
      // 服务端明确拒绝：结果已确定（本次未写入），解除锁定。
      pendingAttempt.value = null
      if (code === 'REVISION_CONFLICT' || code === 'PROPOSAL_CONTENT_CHANGED') proposalStale.value = true
      throw cause
    }
    if (attempt.kind === 'confirm') { pendingAttempt.value = null; await afterConfirm(result as MemoryConfirmResult); return }
    pendingAttempt.value = null
    const ref = result as MemoryProposalRef
    previewReceipt.value = ref.proposal_id
    await loadPreview(ref.proposal_id)
  })
}

async function confirmPreview() {
  const option = previewOption.value, proposal = preview.value
  if (proposal && Date.parse(proposal.expires_at) <= Date.now()) {
    proposalStale.value = true; reviewed.value = false
    notice.value = '这次预览已过期，请明确放弃后重新预览。'; return
  }
  if (!option || !proposal || confirmBlocked.value || writeLocked.value) return
  const path = `/api/proposals/${proposal.id}/confirm`
  const body = { option_id: option.option_id, payload_digest: option.payload_digest, expected_revision: proposal.base_revision }
  await run(async () => {
    let result: MemoryConfirmResult
    try { result = await send<MemoryConfirmResult>(path, body) }
    catch (cause) { rememberUnknown(cause, 'confirm', path, body); return }
    await afterConfirm(result)
  })
}
// 成功写入后的收尾：只有 onSaved 与对应数据读回都成功，才清 savedReceipt 并清草稿标记。
async function afterConfirm(result: MemoryConfirmResult) {
  savedReceipt.value = result
  preview.value = null; previewReceipt.value = null; reviewed.value = false
  try {
    await props.onSaved()
    await readBack(result)
    savedReceipt.value = null
    candidateTouched.value = false
    notice.value = result.operation === 'delete'
      ? '记忆已删除：全部版本文本已清除，原文与旧备份仍按原说明保留。'
      : `已${operationLabel(result.operation)}（版本 v${result.version}）。`
  } catch {
    notice.value = '已保存，但刷新读取失败；结果已保留并暂停后续写入，请用「重新读取」确认后再继续。'
  }
}
async function readBack(result: MemoryConfirmResult) {
  if (result.operation === 'delete') { goBackToList(true); await loadList(0) }
  else if (previewOrigin.value === 'detail') await loadDetail(result.memory_id, 0)
  else if (props.sourceRecordId) await loadCandidates(props.sourceRecordId, false)
}
async function reloadAfterSave() {
  const receipt = savedReceipt.value
  if (!receipt) return
  await run(async () => {
    try {
      await props.onSaved()
      await readBack(receipt)
      savedReceipt.value = null
      candidateTouched.value = false
    } catch { error.value = '重新读取仍未完成，请稍后再试；期间保持暂停写入。' }
  })
}

// 重新预览前必须先明确放弃旧预览（不复用自动 replaces）。
async function abandonPreview() {
  if (writeLocked.value) {
    notice.value = pendingAttempt.value ? '请先重试同一次保存查明结果，再处理预览。' : '操作已保存，请先重新读取结果。'
    return
  }
  const id = activeId.value
  await run(async () => {
    if (id) {
      try { await send(`/api/proposals/${id}/reject`) }
      catch (cause) {
        const failure = cause as ApiError | undefined
        if (!failure || !['PROPOSAL_EXPIRED', 'PROPOSAL_NOT_PENDING', 'NOT_FOUND'].includes(failure.code ?? '')) throw cause
      }
    }
    preview.value = null; previewReceipt.value = null; reviewed.value = false; proposalStale.value = false
    notice.value = '已放弃这次预览，可以重新修改后再预览。'
  })
}
function abandonDraft() {
  if (activeId.value || pendingAttempt.value || savedReceipt.value) {
    notice.value = '请先完成或放弃当前预览；结果未确定的保存必须先查明。'; return
  }
  if (mode.value === 'detail' && detail.value) {
    syncDefinitionFrom(detail.value.memory); candidateTouched.value = false
    notice.value = '已放弃修改草稿，回到当前记忆内容。'
    return
  }
  resetDraft()
  notice.value = '已放弃草稿，回到原句候选。'
}

watch([draftKind, draftScope, draftContent, draftContext, draftOriginal], () => { if (activeId.value) proposalStale.value = true })
watch(() => props.revision, value => {
  if (mode.value === 'source') { ++sourceReadSequence; sourceRecord.value = null; sourceChanged.value = true; sourceError.value = '当前依据已变化，请重新读取来源。' }
  if (previewReceipt.value && preview.value && value !== preview.value.base_revision) proposalStale.value = true
  if (detail.value && value !== detail.value.revision) detailStale.value = true
  if (memoryList.value && value !== memoryList.value.revision) listStale.value = true
})
watch(() => props.sourceRecordId, (value, previous) => {
  if (value === previous) return
  if (draftActive.value) {
    notice.value = '当前有未完成的草稿或预览；请先放弃或确认，再切换到另一条来源。'
    return
  }
  versionsOffset.value = 0; detail.value = null; preview.value = null; previewReceipt.value = null
  if (value) { candidates.value = null; mode.value = 'candidate'; void run(() => loadCandidates(value, false)) }
  else goBackToList(true)
}, { immediate: true })
watch(() => props.active, value => {
  if (!value) { ++sourceReadSequence; sourceRecord.value = null }
  else if (mode.value !== 'context') void run(refreshCurrent)
})
</script>

<template>
  <div hidden v-html="heading"></div>
  <section class="memory-workspace" :class="{ 'context-mode': mode === 'context' }" :aria-busy="uiBusy">
    <div v-if="mode !== 'context'" class="memory-heading">
      <div>
        <h3>{{ mode === 'candidate' ? '整理记忆' : mode === 'source' ? '来源原文' : mode === 'detail' ? '记忆详情' : '个人记忆' }}</h3>
        <p class="muted small">记忆只从你已核对的记录整理；未确认的候选不是有效记忆，删除后文本清除且不再参与检索。</p>
      </div>
      <button v-if="mode !== 'list'" type="button" class="text-button" :disabled="uiBusy" @click="mode === 'source' ? closeSource() : goBackToList()">返回个人记忆</button>
    </div>

    <p v-if="error" class="memory-warning" role="status">{{ error }}</p>
    <p v-if="notice" class="memory-note" role="status">{{ notice }}</p>

    <template v-if="savedReceipt">
      <p class="memory-note" role="status">上次操作已保存：{{ operationLabel(savedReceipt.operation) }} · 版本 v{{ savedReceipt.version }}。结果已保留并暂停后续写入，请重新读取确认。</p>
      <div class="memory-actions">
        <button type="button" :disabled="uiBusy" @click="reloadAfterSave">{{ uiBusy ? '正在读取…' : '重新读取' }}</button>
      </div>
    </template>

    <template v-else-if="pendingAttempt">
      <p class="memory-warning" role="status">上一次写入结果未确定：已保留填写内容与请求键。请重试同一次保存查明结果；查明前不能离开、放弃或重新开始。</p>
      <div class="memory-actions">
        <button class="primary" type="button" :disabled="uiBusy" @click="retryPending">{{ uiBusy ? '正在重试…' : '重试同一次保存（查明结果）' }}</button>
      </div>
    </template>

    <template v-else-if="mode === 'list'">
      <div class="memory-actions"><button type="button" :disabled="uiBusy || writeLocked || !!activeId || candidateTouched" @click="openContext">为当前事项选记忆</button></div>
      <p class="muted small">按当前目标和表达主动读取，本次选用由你判断；不会自动选择或发送。</p>
      <div class="memory-tabs" role="tablist" aria-label="记忆状态">
        <button v-for="state in (['confirmed', 'needs_review', 'deleted'] as MemoryListState[])" :key="state" type="button" role="tab"
          :aria-selected="listState === state" :disabled="uiBusy" @click="selectState(state)">
          {{ stateLabel(state) }}（{{ listCounts[state] }}）
        </button>
      </div>
      <p v-if="listStale" class="memory-warning" role="status">其他窗口修改过记忆，请重新读取。</p>
      <button v-if="memoryList" type="button" :disabled="uiBusy" @click="readList">重新读取记忆</button>
      <button v-if="!memoryList" class="primary" type="button" :disabled="uiBusy" @click="readList">{{ uiBusy ? '正在读取…' : '读取记忆' }}</button>
      <template v-else>
        <p v-if="!memoryList.total" class="muted">这一项下还没有记忆。</p>
        <ul class="memory-list">
          <li v-for="item in memoryList.items" :key="item.id">
            <button type="button" class="memory-row" :disabled="uiBusy" @click="openDetail(item.id)">
              <strong>{{ contentText(item.content) }}</strong>
              <span class="muted small">{{ kindLabel(item.kind) }} · {{ scopeLabel(item.scope) }}{{ item.source?.goal_title ? ' · ' + item.source.goal_title : '' }}</span>
              <span class="muted small">v{{ item.version }} · {{ memoryState(item) }}<template v-if="item.review_reasons.length"> · {{ item.review_reasons.map(reasonText).join('；') }}</template></span>
              <span v-if="item.kind === 'contextual_correction' && item.state !== 'deleted' && !item.original_misunderstanding" class="muted small">尚未填写原误解，不参与当前事项上下文。</span>
            </button>
          </li>
        </ul>
        <nav v-if="memoryList.total > MEMORY_PAGE_SIZE" class="memory-pager" aria-label="记忆分页">
          <button type="button" :disabled="uiBusy || listOffset === 0" @click="turnList(-1)">上一页记忆</button>
          <span>第 {{ pageOf(listOffset) + 1 }} / {{ Math.ceil(memoryList.total / MEMORY_PAGE_SIZE) }} 页</span>
          <button type="button" :disabled="uiBusy || listOffset + MEMORY_PAGE_SIZE >= memoryList.total" @click="turnList(1)">下一页记忆</button>
        </nav>
      </template>
    </template>

    <template v-else-if="mode === 'candidate'">
      <button v-if="!candidates" class="primary" type="button" :disabled="uiBusy || !sourceRecordId" @click="readCandidates">{{ uiBusy ? '正在读取…' : '读取候选' }}</button>
      <template v-else>
        <p v-if="candidates.existing_memory_id" class="memory-note" role="status">
          {{ blockedText(candidates.blocked_reason ?? 'existing_memory') }}
          <button type="button" class="text-button" :disabled="uiBusy" @click="openDetail(candidates.existing_memory_id)">查看这条记忆</button>
        </p>
        <template v-else-if="candidates.blocked_reason || !candidates.source?.valid">
          <p class="memory-warning" role="status">{{ blockedText(candidates.blocked_reason ?? '') }}</p>
        </template>
        <template v-else>
          <form class="memory-form" @submit.prevent="previewAdopt">
            <p v-if="candidates.seed === null" class="muted small">确认原句较长，请查看来源后手动整理记忆内容；不会自动截断原文。</p>
            <p class="muted small">来源：{{ candidates.source?.goal_title ?? '未关联目标' }} · 确认原句{{ candidates.source?.superseded_by_id ? '（原文已有新版本，需复核）' : '' }}</p>
            <button v-if="candidates.source" type="button" class="text-button" :disabled="uiBusy" @click="openSource(candidates.source.record_id)">查看来源原文</button>
            <label>记忆类别<select v-model="draftKind" :disabled="uiBusy" required @change="touch"><option value="" disabled>请选择</option><option value="stable_preference">稳定偏好</option><option value="goal_background">目标背景</option><option value="contextual_correction">有语境纠错</option></select></label>
            <label>适用范围<select v-model="draftScope" :disabled="uiBusy" required @change="touch"><option value="" disabled>请选择</option><option value="global">全局</option><option value="goal" :disabled="!sourceGoalId">仅这个目标{{ sourceGoalTitle ? '（' + sourceGoalTitle + '）' : '' }}</option></select></label>
            <label v-if="draftKind === 'contextual_correction'">原误解（由你亲自填写）<textarea v-model="draftOriginal" :disabled="uiBusy" rows="3" :maxlength="MEMORY_MISUNDERSTANDING_MAX * 2" @input="touch"></textarea></label>
            <p v-if="draftKind === 'contextual_correction'" class="muted small">来源事实是依据，不会自动作为原误解；请明确写下需要纠正的理解。</p>
            <label>{{ draftKind === 'contextual_correction' ? '修正内容' : '记忆内容' }}<textarea v-model="draftContent" :disabled="uiBusy" rows="4" :maxlength="MEMORY_CONTENT_MAX * 2" @input="touch"></textarea></label>
            <label v-if="draftKind === 'contextual_correction'">触发语境<textarea v-model="draftContext" :disabled="uiBusy" rows="3" :maxlength="MEMORY_CONTEXT_MAX * 2" @input="touch"></textarea></label>
            <p v-if="draftError" class="muted small">{{ draftError }}</p>
            <div class="memory-actions">
              <button class="primary" type="submit" :disabled="uiBusy || !!draftError || guardBlocked || writeLocked || !!activeId">{{ uiBusy ? '正在生成…' : '预览这条记忆' }}</button>
              <button v-if="candidateTouched" type="button" :disabled="uiBusy" @click="abandonDraft">放弃草稿</button>
              <button type="button" :disabled="uiBusy" @click="exitAll">{{ candidateTouched ? '放弃草稿并退出' : '退出整理' }}</button>
            </div>
          </form>
        </template>
      </template>
    </template>

    <template v-else-if="mode === 'detail' && detail">
      <p v-if="detailStale" class="memory-warning" role="status">这条记忆已被其他窗口修改，请重新读取。</p>
      <dl class="memory-detail">
        <div><dt>内容</dt><dd>{{ contentText(detail.memory.content) }}</dd></div>
        <div><dt>类别 / 范围</dt><dd>{{ kindLabel(detail.memory.kind) }} · {{ scopeLabel(detail.memory.scope) }}</dd></div>
        <div v-if="detail.memory.kind === 'contextual_correction'"><dt>原误解</dt><dd>{{ detail.memory.original_misunderstanding ?? (detail.memory.state === 'deleted' ? '（已清除文本）' : '尚未填写，不参与当前事项上下文') }}</dd></div>
        <div v-if="detail.memory.kind === 'contextual_correction'"><dt>触发语境</dt><dd>{{ contextText(detail.memory.context) }}</dd></div>
        <div><dt>状态</dt><dd>{{ memoryState(detail.memory) }} · 版本 v{{ detail.memory.version }}<template v-if="detail.memory.review_reasons.length"> · {{ detail.memory.review_reasons.map(reasonText).join('；') }}</template></dd></div>
        <div><dt>来源</dt><dd>{{ detail.memory.source?.goal_title ?? '未关联目标' }} · {{ detail.memory.source?.fact_id ? '已核对事实' : '无确认事实' }}{{ detail.memory.source?.superseded_by_id ? ' · 原文已被新版本替代' : '' }}
          <button v-if="detail.memory.source" type="button" class="text-button" :disabled="uiBusy" @click="openSource(detail.memory.source.record_id)">查看来源原文</button>
        </dd></div>
      </dl>

      <h4>历史版本（只读）</h4>
      <ul class="memory-list">
        <li v-for="version in detail.versions" :key="version.version">
          <p>{{ contentText(version.definition.content) }}<span v-if="version.redacted" class="muted small">（已清除文本）</span></p>
          <p class="muted small">v{{ version.version }} · {{ kindLabel(version.definition.kind) }} · {{ scopeLabel(version.definition.scope) }}<template v-if="version.definition.context"> · {{ contextText(version.definition.context) }}</template></p>
          <p v-if="version.definition.kind === 'contextual_correction'" class="muted small">原误解：{{ version.definition.original_misunderstanding ?? (version.redacted ? '（已清除文本）' : '该版本尚未填写') }}</p>
        </li>
      </ul>
      <nav v-if="detail.versions_total > MEMORY_PAGE_SIZE" class="memory-pager" aria-label="版本分页">
        <button type="button" :disabled="uiBusy || versionsOffset === 0" @click="turnVersions(-1)">上一页版本</button>
        <span>第 {{ pageOf(versionsOffset) + 1 }} / {{ Math.ceil(detail.versions_total / MEMORY_PAGE_SIZE) }} 页</span>
        <button type="button" :disabled="uiBusy || versionsOffset + MEMORY_PAGE_SIZE >= detail.versions_total" @click="turnVersions(1)">下一页版本</button>
      </nav>

      <template v-if="detail.memory.state === 'deleted'">
        <p class="muted small">这条记忆已删除：文本已清除，只保留最小元数据。本批不提供重建；如来源原文仍在，请到新原文重新核对后手动整理。</p>
      </template>
      <template v-else>
        <p class="muted small">修改会保留旧版本与来源；要彻底移除文本请使用删除。</p>
        <form class="memory-form" @submit.prevent="previewUpdate">
          <p class="muted small">类别保持为{{ kindLabel(detail.memory.kind) }}；范围与内容可修改。</p>
          <label>适用范围<select v-model="draftScope" :disabled="uiBusy" @change="touch"><option value="global">全局</option><option value="goal" :disabled="!sourceGoalId">仅这个目标</option></select></label>
          <label v-if="draftKind === 'contextual_correction'">原误解（由你亲自填写）<textarea v-model="draftOriginal" :disabled="uiBusy" rows="3" :maxlength="MEMORY_MISUNDERSTANDING_MAX * 2" @input="touch"></textarea></label>
          <label>{{ draftKind === 'contextual_correction' ? '修正内容' : '记忆内容' }}<textarea v-model="draftContent" :disabled="uiBusy" rows="4" :maxlength="MEMORY_CONTENT_MAX * 2" @input="touch"></textarea></label>
          <label v-if="draftKind === 'contextual_correction'">触发语境<textarea v-model="draftContext" :disabled="uiBusy" rows="3" :maxlength="MEMORY_CONTEXT_MAX * 2" @input="touch"></textarea></label>
          <p v-if="detail.memory.source && !detail.memory.source.valid" class="muted small">来源确认事实已失效：只能查看或删除，不能修改。</p>
          <p v-if="draftError" class="muted small">{{ draftError }}</p>
          <div class="memory-actions">
            <button class="primary" type="submit" :disabled="uiBusy || !!draftError || guardBlocked || writeLocked || !!activeId || (detail.memory.source ? !detail.memory.source.valid : false)">{{ uiBusy ? '正在生成…' : '预览修改' }}</button>
            <button v-if="detail.memory.kind === 'contextual_correction'" type="button"
              :disabled="uiBusy || candidateTouched || writeLocked || !!activeId || (detail.memory.disabled && (guardBlocked || detail.memory.effective_state !== 'confirmed' || !detail.memory.source?.valid || !detail.memory.original_misunderstanding?.trim() || !detail.memory.context?.trim() || !detail.memory.content?.trim()))"
              @click="previewToggle">{{ detail.memory.disabled ? '启用这条纠错…' : '停用这条纠错…' }}</button>
            <button type="button" :disabled="uiBusy || writeLocked || !!activeId" @click="previewDelete">删除这条记忆…</button>
            <button v-if="candidateTouched" type="button" :disabled="uiBusy" @click="abandonDraft">放弃草稿</button>
            <button type="button" :disabled="uiBusy" @click="exitAll">{{ candidateTouched ? '放弃草稿并退出' : '退出' }}</button>
          </div>
        </form>
      </template>
    </template>

    <MemoryContextPanel v-if="contextVisited" v-show="mode === 'context' && !savedReceipt && !pendingAttempt && !activeId && !candidateTouched"
      :active="contextActive" :revision="revision" :write-locked="writeLocked || !!activeId || candidateTouched"
      :source-guard-ids="sourceGuardIds" :on-back="goBackToList"
      @busy="contextBusy = $event" @source-guard-add="addSharedGuard" @source-guard-clear="clearSharedGuard" />

    <section v-if="activeId" class="memory-preview">
      <h4>{{ preview ? operationLabel(previewOption?.changes.operation ?? 'adopt') : '预览已创建，读取中' }}</h4>
      <p v-if="proposalStale" class="memory-warning" role="status">内容或材料已变化，这次预览不能确认；请放弃后重新预览。</p>
      <template v-if="previewOption">
        <dl class="memory-detail">
          <div><dt>本次内容</dt><dd>{{ previewOption.impact.after ? contentText(previewOption.impact.after.content) : '（删除这条记忆）' }}</dd></div>
          <div v-if="previewOption.impact.before"><dt>修改前</dt><dd>{{ contentText(previewOption.impact.before.content) }}</dd></div>
          <div v-if="previewOption.impact.before"><dt>原类别 / 范围</dt><dd>{{ kindLabel(previewOption.impact.before.kind) }} · {{ scopeLabel(previewOption.impact.before.scope) }}<template v-if="previewOption.impact.before.scope==='goal'"> · {{ previewOption.changes.source?.goal_title ?? previewOption.impact.before.goal_id }}</template></dd></div>
          <div v-if="previewOption.impact.before?.context"><dt>原触发语境</dt><dd>{{ previewOption.impact.before.context }}</dd></div>
          <div v-if="previewOption.impact.before?.kind === 'contextual_correction'"><dt>原误解（修改前）</dt><dd>{{ previewOption.impact.before.original_misunderstanding ?? '原预览尚未记录' }}</dd></div>
          <div><dt>类别 / 范围</dt><dd>{{ previewOption.impact.after ? kindLabel(previewOption.impact.after.kind) + ' · ' + scopeLabel(previewOption.impact.after.scope) : '—' }}</dd></div>
          <div v-if="previewOption.impact.after?.scope==='goal'"><dt>适用目标</dt><dd>{{ previewOption.changes.source?.goal_title ?? previewOption.impact.after.goal_id }}</dd></div>
          <div v-if="previewOption.impact.after?.context"><dt>触发语境</dt><dd>{{ previewOption.impact.after.context }}</dd></div>
          <div v-if="previewOption.impact.after?.kind === 'contextual_correction'"><dt>原误解（本次）</dt><dd>{{ previewOption.impact.after.original_misunderstanding ?? '原预览尚未记录' }}</dd></div>
          <div><dt>原停用状态</dt><dd>{{ disabledText(previewOption.impact.disabled_before) }}</dd></div>
          <div><dt>本次停用状态</dt><dd>{{ previewOption.changes.operation === 'delete' ? '删除后清除' : disabledText(previewOption.impact.disabled_after) }}</dd></div>
          <div><dt>来源状态</dt><dd>{{ previewOption.changes.source?.valid ? '来源有效，仍需亲自核对内容' : '来源当前无效或需复核' }}<button v-if="previewOption.changes.source" type="button" class="text-button" :disabled="uiBusy" @click="openSource(previewOption.changes.source.record_id)">查看来源原文</button></dd></div>
          <div v-if="['disable', 'enable'].includes(previewOption.changes.operation)"><dt>内容保留</dt><dd>本次只改变停用状态，全部内容与版本保留。停用后不参与当前事项上下文。</dd></div>
          <div v-if="previewOption.impact.clears_history"><dt>清除范围</dt><dd>将清除这条记忆全部版本的内容、语境与原误解，以及相关记忆预览文本；原文、已确认事实与旧普通备份仍保留。</dd></div>
        </dl>
        <p v-if="previewOption.changes.operation === 'delete'" class="memory-warning" role="status">永久删除：删除后不再参与检索或发送，且本批不能重建。请亲自核对后确认。</p>
        <p v-if="!proposalStale && ['adopt', 'update', 'enable'].includes(previewOption.changes.operation) && guardBlocked" class="memory-warning" role="status">还有来源没有成功读回，已暂停确认；请重新读取来源并再次人工核对。</p>
        <ul v-if="previewOption.assumptions.length" class="muted small"><li v-for="text in previewOption.assumptions" :key="text">{{ text }}</li></ul>
        <label v-if="!proposalStale" class="memory-check">
          <input v-model="reviewed" type="checkbox" :disabled="uiBusy">
          <span>{{ previewOption.changes.operation === 'delete' ? '我已核对将清除的内容范围，确认永久删除。' : '我已核对来源、内容与范围。' }}</span>
        </label>
      </template>
      <p v-else-if="previewReceipt" class="muted small">预览已创建；读取失败不会重新创建，可以重试读取。</p>
      <div class="memory-actions">
        <button v-if="preview && previewOption && !proposalStale" class="primary" type="button" :disabled="uiBusy || confirmBlocked || writeLocked" @click="confirmPreview">{{ uiBusy ? '正在保存…' : '确认' }}</button>
        <button v-if="previewReceipt && !preview" type="button" :disabled="uiBusy" @click="retryReadPreview">重试读取预览</button>
        <button type="button" :disabled="uiBusy || writeLocked" @click="abandonPreview">放弃这次预览</button>
      </div>
    </section>

    <section v-if="mode === 'source'" class="memory-source">
      <p v-if="sourceError" class="memory-warning" role="status">{{ sourceChanged ? '来源或当前依据已变化：' : '来源暂时未读回：' }}{{ sourceError }}。{{ sourceChanged ? '请返回重新读取当前材料。' : '这不代表来源被替代；关闭本提示不能解除确认限制。' }}</p>
      <template v-else-if="sourceRecord">
        <p v-if="sourceRecord.record.superseded_by_id" class="memory-warning" role="status">这条原文已被新版本替代，请核对后再决定是否继续整理。</p>
        <p class="memory-raw">{{ sourceRecord.record.raw_text }}</p>
        <p class="muted small">{{ sourceRecord.record.occurred_on ?? '发生日期未知' }}</p>
      </template>
      <button type="button" class="text-button" :disabled="uiBusy || !sourceTarget" @click="sourceTarget && openSource(sourceTarget)">重新读取来源</button>
    </section>
  </section>
</template>

<style scoped>
.memory-workspace { border-top: 1px solid var(--line); margin-top: 32px; padding-top: 20px; max-width: 72ch; overflow-wrap: anywhere; }
.memory-workspace.context-mode { border-top: 0; margin-top: 0; padding-top: 0; }
.memory-heading { display: flex; gap: 16px; align-items: flex-start; justify-content: space-between; }
.memory-heading > div { min-width: 0; }
.memory-heading > button { flex-shrink: 0; white-space: nowrap; }
.memory-heading h3 { font-size: 18px; margin: 0 0 8px; }
.memory-workspace h4 { font-size: 15px; margin: 24px 0 10px; }
.memory-warning { color: #775218; background: #fff6e8; border-radius: 8px; padding: 12px 16px; line-height: 1.6; }
.memory-note { color: var(--positive); line-height: 1.6; }
.memory-tabs { display: flex; flex-wrap: wrap; gap: 12px; margin: 16px 0; }
.memory-tabs button { border: 0; border-bottom: 2px solid transparent; border-radius: 0; background: transparent; color: var(--muted); padding: 8px 4px; min-height: 40px; }
.memory-tabs button[aria-selected='true'] { color: var(--accent); border-bottom-color: var(--accent); font-weight: 600; }
.memory-list { list-style: none; margin: 16px 0; padding: 0; }
.memory-list li { border-bottom: 1px solid var(--line); padding: 14px 0; }
.memory-row { width: 100%; display: grid; gap: 4px; text-align: left; border: 0; border-radius: 0; background: #fff; padding: 8px 0; }
.memory-row:hover:not(:disabled) { background: #f6f9ff; }
.memory-row strong { font-size: 15px; }
.memory-pager { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin: 16px 0; font-size: 13px; color: var(--muted); }
.memory-form { display: grid; gap: 14px; margin: 16px 0; }
.memory-form select { font: inherit; color: var(--ink); background: var(--surface); width: 100%; min-height: 44px; padding: 8px 12px; border: 1px solid var(--line); border-radius: 6px; }
.memory-form > .text-button { justify-self: start; }
.memory-form label { display: grid; gap: 6px; margin: 0; }
.memory-actions { display: flex; flex-wrap: wrap; gap: 12px; margin: 16px 0; }
.memory-detail { margin: 16px 0; }
.memory-detail > div { display: grid; grid-template-columns: 96px 1fr; gap: 12px; padding: 10px 0; border-bottom: 1px solid var(--line); }
.memory-detail dt { color: var(--muted); }
.memory-detail dd { margin: 0; white-space: pre-wrap; }
.memory-check { display: flex; flex-direction: row; gap: 10px; align-items: flex-start; margin: 16px 0; }
.memory-check input { width: auto; margin-top: 3px; }
.memory-preview { margin-top: 28px; padding-top: 20px; border-top: 1px solid var(--line); }
.memory-source { margin-top: 24px; }
.memory-raw { white-space: pre-wrap; max-height: 40vh; overflow-y: auto; padding: 12px; background: var(--accent-soft); border-radius: 8px; }
@media (max-width: 760px) {
  .memory-workspace { max-width: 100%; }
  .memory-heading { flex-direction: column; }
  .memory-detail > div { grid-template-columns: 1fr; gap: 4px; }
  .memory-actions button { flex: 1 1 140px; }
}
</style>
