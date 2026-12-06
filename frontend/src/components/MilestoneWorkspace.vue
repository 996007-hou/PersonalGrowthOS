<!-- THESIS: 在目标里按需核对阶段成果、来源与标准。
OWN-WORLD: 沿用 A 深蓝导航、白色工作面、蓝色操作和分隔行。
STORY: 定义阶段，选确认记录，说明成果与未完成事项，再独立验收或重开。
FIRST VIEWPORT: 折叠入口位于目标任务进度之后；展开为短列表，进入详情才维护依据。
FORM: 已有目标详情的局部扩展，无概念抽签；表单与预览保持正常文档流。 -->
<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { api, ApiError, commandSender } from '../api'
import type { GoalSummary } from '../api'
import type { EvidenceInput, EvidenceSource, Milestone, MilestoneDefinition, MilestoneDetail, MilestoneList, MilestoneProposal, MilestoneReview } from '../milestone-api'
import type { RecordDetail } from '../record-api'

const props = defineProps<{ goal: GoalSummary; active: boolean; disabled: boolean; onSaved: (revision: number) => Promise<void> }>()
const emit = defineEmits<{ busy: [value: boolean]; preview: [value: boolean]; draft: [value: boolean] }>()
const expanded = ref(false), loading = ref(false), error = ref(''), notice = ref(''), stale = ref(false)
type Mode = 'list' | 'detail' | 'definition' | 'evidence' | 'review' | 'preview' | 'source'
const mode = ref<Mode>('list'), editMode = ref<Mode>('definition'), sourceReturn = ref<Mode>('detail')
const items = ref<Milestone[]>([]), total = ref(0), page = ref(0), rev = ref(0)
const detail = ref<MilestoneDetail | null>(null), proposal = ref<MilestoneProposal | null>(null)
const facts = ref<EvidenceSource[]>([]), factsTotal = ref(0), factsPage = ref(0)
const evidencePage = ref(0), selectedPage = ref(0), historyPage = ref(0)
const historyEvidencePage = ref<Record<string, number>>({})
const beforeEvidencePage = ref(0)
const source = ref<RecordDetail | null>(null), heading = ref<HTMLElement>()
const lastSavedId = ref<string>()
const definition = ref<MilestoneDefinition>({ title: '', expected_outcome: '', acceptance_criteria: '', due_on: null })
const picked = ref<EvidenceInput[]>([]), decision = ref<'accepted' | 'reopened'>('accepted'), note = ref(''), criteriaMet = ref(false)
const dirty = ref(false), uncertain = ref(false)
const request = ref<{ path: string; body: unknown; action: 'preview' | 'confirm' | 'reject' } | null>(null)
const send = commandSender()
const acceptedEditNotice = '当前阶段已验收。修改标准或依据时，原验收历史仍保留；内容变化后会标记“需复核”，请重新核对验收。'
const current = computed(() => detail.value?.milestone)
const option = computed(() => proposal.value?.options[0])
const archived = computed(() => props.goal.status === 'archived')
const locked = computed(() => props.disabled || loading.value || uncertain.value)
const visibleEvidence = computed(() => current.value?.evidence.slice(evidencePage.value * 7, evidencePage.value * 7 + 7) ?? [])
const visiblePicked = computed(() => picked.value.slice(selectedPage.value * 7, selectedPage.value * 7 + 7))
const hasInvalid = computed(() => current.value?.evidence.some(item => !item.source_valid))
watch(dirty, value => emit('draft', value))
watch(proposal, value => emit('preview', !!value))
watch(() => props.goal.id, () => {
  expanded.value = false; mode.value = 'list'; detail.value = null; proposal.value = null
  items.value = []; page.value = 0; dirty.value = false; notice.value = ''; error.value = ''; lastSavedId.value = undefined
})
watch(() => props.active, value => { if (value && expanded.value && !dirty.value && !proposal.value && !loading.value) void run(refreshCurrent) })
function markDirty() { dirty.value = true; stale.value = false }
function minutes(value: number | null) { return value === null ? '用时未记录' : `${value} 分钟` }
async function focusHeading() { await nextTick(); heading.value?.focus() }
async function run(action: () => Promise<void>) {
  if (loading.value) return
  loading.value = true; emit('busy', true); error.value = ''
  try { await action() } catch (cause) {
    if (cause instanceof ApiError) {
      error.value = cause.message
      stale.value = ['REVISION_CONFLICT', 'PROPOSAL_EXPIRED', 'PROPOSAL_NOT_PENDING', 'PROPOSAL_CONTENT_CHANGED', 'MILESTONE_EVIDENCE_INVALID'].includes(cause.code)
      request.value = null; uncertain.value = false
    } else {
      uncertain.value = !!request.value
      error.value = uncertain.value ? '操作结果尚未确定，输入已保留。请重试同一操作。' : '读取失败，请重新读取。已有输入保留。'
    }
  } finally { loading.value = false; emit('busy', false) }
}
async function loadList() {
  const result = await api<MilestoneList>(`/api/goals/${props.goal.id}/milestones?offset=${page.value * 7}&limit=7`)
  items.value = result.items; total.value = result.total; rev.value = result.revision
  if (!archived.value && mode.value === 'list' && result.proposal?.state === 'pending') { restoreProposal(result.proposal); mode.value = 'preview' }
}
async function loadDetail(id = current.value?.id ?? lastSavedId.value) {
  if (!id) return
  const result = await api<MilestoneDetail>(`/api/milestones/${id}?history_offset=${historyPage.value * 7}&limit=7`)
  detail.value = result; rev.value = result.revision
}
async function refreshCurrent() { await loadList(); if (current.value || lastSavedId.value) await loadDetail() }
function restoreProposal(value: MilestoneProposal) {
  if (archived.value) return
  proposal.value = value
  const change = value.options[0]!.changes
  editMode.value = change.operation === 'definition' ? 'definition' : change.operation === 'evidence' ? 'evidence' : 'review'
  if (change.operation === 'definition') definition.value = { ...change.input as MilestoneDefinition }
  if (change.operation === 'evidence') picked.value = (change.input as { evidence: EvidenceInput[] }).evidence.map(item => ({ ...item }))
  if (change.operation === 'review') {
    const input = change.input as { decision: 'accepted' | 'reopened'; note: string; criteria_met: boolean }
    decision.value = input.decision; note.value = input.note; criteriaMet.value = input.criteria_met
  }
  dirty.value = true
}
async function toggle() {
  if (expanded.value && !dirty.value && !proposal.value) { expanded.value = false; return }
  expanded.value = true; await run(loadList); await focusHeading()
}
async function open(item: Milestone) {
  historyPage.value = 0; evidencePage.value = 0; notice.value = ''; mode.value = 'detail'
  await run(async () => {
    await loadDetail(item.id)
    if (!archived.value && detail.value?.proposal?.state === 'pending') { restoreProposal(detail.value.proposal); mode.value = 'preview' }
  }); await focusHeading()
}
function editDefinition(create = false) {
  if (create) detail.value = null
  definition.value = current.value ? { title: current.value.title, expected_outcome: current.value.expected_outcome, acceptance_criteria: current.value.acceptance_criteria, due_on: current.value.due_on } : { title: '', expected_outcome: '', acceptance_criteria: '', due_on: null }
  editMode.value = 'definition'; mode.value = 'definition'; markDirty(); void focusHeading()
}
async function loadFacts() {
  const result = await api<{ items: EvidenceSource[]; total: number; revision: number }>(`/api/goals/${props.goal.id}/milestone-facts?offset=${factsPage.value * 7}&limit=7`)
  facts.value = result.items; factsTotal.value = result.total; rev.value = result.revision
}
async function editEvidence() {
  picked.value = current.value!.evidence.map(({ fact_id, achievement, unfinished }) => ({ fact_id, achievement, unfinished }))
  factsPage.value = 0; selectedPage.value = 0; editMode.value = 'evidence'; mode.value = 'evidence'; markDirty()
  await run(loadFacts); await focusHeading()
}
function choose(fact: EvidenceSource, checked: boolean) {
  if (checked) picked.value.push({ fact_id: fact.fact_id, achievement: fact.statement, unfinished: '' })
  else picked.value = picked.value.filter(item => item.fact_id !== fact.fact_id)
  selectedPage.value = Math.min(selectedPage.value, Math.max(0, Math.ceil(picked.value.length / 7) - 1)); markDirty()
}
function beginReview(value: 'accepted' | 'reopened') {
  decision.value = value; note.value = ''; criteriaMet.value = false
  editMode.value = 'review'; mode.value = 'review'; markDirty(); void focusHeading()
}
async function preview() {
  await run(async () => {
    // Refresh only the global revision. Current draft stays authoritative for this request.
    rev.value = (await api<{ revision: number }>('/api/goals')).revision
    const base = { expected_revision: rev.value, replaces_proposal_id: !stale.value ? proposal.value?.id ?? null : null }
    let path: string, body: unknown
    if (editMode.value === 'definition') {
      path = `/api/goals/${props.goal.id}/milestone-proposals`
      body = { ...base, milestone_id: current.value?.id ?? null, definition: { ...definition.value, due_on: definition.value.due_on || null } }
    } else if (editMode.value === 'evidence') {
      path = `/api/milestones/${current.value!.id}/evidence-proposals`; body = { ...base, evidence: picked.value }
    } else {
      path = `/api/milestones/${current.value!.id}/review-proposals`
      body = { ...base, decision: decision.value, note: note.value, criteria_met: criteriaMet.value }
    }
    request.value = { path, body: JSON.parse(JSON.stringify(body)), action: 'preview' }; await performRequest()
  }); await focusHeading()
}
async function performRequest() {
  const pending = request.value!
  const result = await send<{ proposal?: MilestoneProposal; milestone_id?: string; revision: number }>(pending.path, pending.body)
  request.value = null; uncertain.value = false; stale.value = false
  if (pending.action === 'preview') { proposal.value = result.proposal!; evidencePage.value = 0; beforeEvidencePage.value = 0; mode.value = 'preview'; return }
  proposal.value = null
  if (pending.action === 'reject') { mode.value = editMode.value; notice.value = '已放弃预览，输入仍保留。'; return }
  dirty.value = false; mode.value = 'detail'; historyPage.value = 0; evidencePage.value = 0
  lastSavedId.value = result.milestone_id
  notice.value = '阶段操作已保存。'
  // Successful mutation is acknowledged before any readback which may fail.
  let readFailed = false
  try { await props.onSaved(result.revision) } catch { readFailed = true }
  try { await loadDetail(result.milestone_id); await loadList() } catch { readFailed = true }
  if (readFailed) { notice.value = '阶段操作已保存，但读取失败。请重新读取，勿重复新增。'; error.value = '保存结果已确认。'; }
}
async function confirm() {
  if (!proposal.value || !option.value) return
  request.value = { path: `/api/proposals/${proposal.value.id}/confirm`, body: { option_id: option.value.option_id, payload_digest: option.value.payload_digest, expected_revision: proposal.value.base_revision }, action: 'confirm' }
  await run(performRequest); await focusHeading()
}
async function reject() {
  request.value = { path: `/api/proposals/${proposal.value!.id}/reject`, body: {}, action: 'reject' }
  await run(performRequest)
}
async function discard() {
  if (proposal.value) return
  dirty.value = false; error.value = ''; notice.value = ''; mode.value = current.value ? 'detail' : 'list'
  await run(refreshCurrent); await focusHeading()
}
async function showSource(id: string, keepReturn = false) {
  if (!keepReturn) sourceReturn.value = mode.value
  await run(async () => { source.value = await api<RecordDetail>(`/api/records/${id}`); mode.value = 'source' }); await focusHeading()
}
async function changePage(target: 'list' | 'facts' | 'history', delta: number) {
  if (target === 'list') { page.value += delta; await run(loadList) }
  if (target === 'facts') { factsPage.value += delta; await run(loadFacts) }
  if (target === 'history') { historyPage.value += delta; await run(() => loadDetail()) }
}
function historyEvidence(review: MilestoneReview) {
  const from = (historyEvidencePage.value[review.id] ?? 0) * 7
  return review.snapshot.evidence.slice(from, from + 7)
}
</script>

<template>
  <section class="milestone-workspace" aria-label="阶段成果与验收">
    <button class="text-button milestone-toggle" :disabled="locked || dirty || !!proposal" :aria-expanded="expanded" @click="toggle">{{ expanded ? '收起阶段成果' : '阶段成果与验收' }}</button>
    <div v-if="expanded" class="milestone-content">
      <h3 ref="heading" tabindex="-1">{{ mode === 'source' ? '记录依据原文' : mode === 'preview' ? '核对阶段操作' : current?.title ?? '阶段成果' }}</h3>
      <p v-if="archived" class="muted small">已删除目标的阶段和历史只读。</p>
      <p v-if="notice" class="milestone-notice" role="status">{{ notice }}</p>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <p v-if="loading" role="status" class="muted small">正在读取或保存…</p>
      <div v-if="uncertain" class="milestone-actions"><button :disabled="loading" @click="run(performRequest)">重试同一操作</button></div>
      <button v-else-if="error" class="text-button" :disabled="locked" @click="run(refreshCurrent)">重新读取阶段</button>

      <template v-if="mode === 'list'">
        <p class="muted small">阶段验收独立于任务完成、实际分钟和目标验收，请按成果与标准亲自核对。</p>
        <p v-if="!total && !loading">还没有阶段。先写一个可检查的成果与标准。</p>
        <button v-if="!archived" :disabled="locked" @click="editDefinition(true)">新增阶段</button>
        <ul class="milestone-list"><li v-for="item in items" :key="item.id"><button class="text-button" :disabled="locked" @click="open(item)">{{ item.title }}</button><span>{{ item.status === 'accepted' ? '已验收' : '待验收' }}{{ item.needs_review ? ' · 需复核' : '' }}</span><p class="muted small">{{ item.expected_outcome }}</p></li></ul>
        <nav v-if="total > 7" class="milestone-pager" aria-label="阶段分页"><button :disabled="locked || !page" @click="changePage('list', -1)">上一页阶段</button><span>{{ page + 1 }} / {{ Math.ceil(total / 7) }}</span><button :disabled="locked || (page + 1) * 7 >= total" @click="changePage('list', 1)">下一页阶段</button></nav>
      </template>

      <template v-else-if="mode === 'detail' && current">
        <button class="text-button" :disabled="locked" @click="mode='list'; run(loadList)">返回阶段列表</button>
        <p class="milestone-state">{{ current.status === 'accepted' ? '已验收' : '待验收' }}{{ current.needs_review ? ' · 需复核' : '' }}</p>
        <p v-for="reason in current.review_reasons" :key="reason" class="milestone-warning">{{ reason }}</p>
        <dl class="milestone-definition"><dt>预期成果</dt><dd>{{ current.expected_outcome }}</dd><dt>验收标准</dt><dd>{{ current.acceptance_criteria }}</dd><dt>阶段期限</dt><dd>{{ current.due_on ?? '未设置' }}</dd></dl>
        <div v-if="!archived" class="milestone-actions"><button :disabled="locked" @click="editDefinition()">修改阶段标准</button><button :disabled="locked" @click="editEvidence">关联记录依据</button><button class="primary" :disabled="locked || !current.evidence.length || hasInvalid" @click="beginReview('accepted')">{{ current.status === 'accepted' ? '重新核对验收' : '核对阶段验收' }}</button><button v-if="current.status === 'accepted'" :disabled="locked" @click="beginReview('reopened')">重新打开阶段</button></div>
        <h4>记录依据（{{ current.evidence.length }}）</h4><p v-if="!current.evidence.length" class="muted small">先在成长记录中确认同目标的事实，再关联阶段依据。用时可以留空。</p>
        <ol class="milestone-evidence"><li v-for="item in visibleEvidence" :key="item.fact_id"><strong>{{ item.achievement }}</strong><p>{{ item.unfinished ? `仍未完成：${item.unfinished}` : '未注明未完成事项' }}</p><p class="muted small">{{ item.occurred_on ?? '日期未知' }} · {{ minutes(item.duration_minutes) }}{{ !item.source_valid ? ' · 来源失效，需复核' : '' }}</p><button class="text-button" :disabled="locked" @click="showSource(item.record_id)">查看依据原文</button></li></ol>
        <nav v-if="current.evidence.length > 7" class="milestone-pager" aria-label="阶段依据分页"><button :disabled="locked || !evidencePage" @click="evidencePage--">上一页依据</button><span>{{ evidencePage + 1 }} / {{ Math.ceil(current.evidence.length / 7) }}</span><button :disabled="locked || (evidencePage + 1) * 7 >= current.evidence.length" @click="evidencePage++">下一页依据</button></nav>
        <h4>验收与重开历史（{{ detail!.reviews_total }}）</h4><p v-if="!detail!.reviews_total" class="muted small">尚无独立验收记录。</p>
        <details v-for="review in detail!.reviews" :key="review.id" class="milestone-history"><summary>{{ review.decision === 'accepted' ? '确认验收' : '重新打开' }} · {{ new Date(review.created_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) }}</summary><p>{{ review.note }}</p><p>当时标准：{{ review.snapshot.definition.acceptance_criteria }}</p><ul class="milestone-evidence"><li v-for="item in historyEvidence(review)" :key="item.fact_id"><strong>{{ item.achievement }}</strong><p>仍未完成：{{ item.unfinished || '未注明' }}</p><button class="text-button" :disabled="locked" @click="showSource(item.record_id)">查看当时原文</button></li></ul><nav v-if="review.snapshot.evidence.length > 7" class="milestone-pager" aria-label="历史依据分页"><button :disabled="locked || !(historyEvidencePage[review.id] ?? 0)" @click="historyEvidencePage[review.id]=(historyEvidencePage[review.id] ?? 0)-1">上一页历史依据</button><span>{{ (historyEvidencePage[review.id] ?? 0) + 1 }}</span><button :disabled="locked || ((historyEvidencePage[review.id] ?? 0) + 1) * 7 >= review.snapshot.evidence.length" @click="historyEvidencePage[review.id]=(historyEvidencePage[review.id] ?? 0)+1">下一页历史依据</button></nav></details>
        <nav v-if="detail!.reviews_total > 7" class="milestone-pager" aria-label="验收历史分页"><button :disabled="locked || !historyPage" @click="changePage('history', -1)">上一页验收</button><span>{{ historyPage + 1 }} / {{ Math.ceil(detail!.reviews_total / 7) }}</span><button :disabled="locked || (historyPage + 1) * 7 >= detail!.reviews_total" @click="changePage('history', 1)">下一页验收</button></nav>
      </template>

      <form v-else-if="mode === 'definition'" class="milestone-form" @submit.prevent="preview">
        <label>阶段名称<input v-model="definition.title" maxlength="160" required :disabled="locked" @input="markDirty"></label>
        <label>预期成果<textarea v-model="definition.expected_outcome" rows="2" maxlength="4000" required :disabled="locked" @input="markDirty" /></label>
        <label>验收标准<textarea v-model="definition.acceptance_criteria" rows="3" maxlength="4000" required :disabled="locked" @input="markDirty" /></label>
        <label>阶段期限（可选）<input v-model="definition.due_on" type="date" :disabled="locked" @input="markDirty"></label>
        <p v-if="current?.status === 'accepted'" class="muted small">{{ acceptedEditNotice }}</p>
        <div class="milestone-actions"><button class="primary" :disabled="locked">预览阶段标准</button><button type="button" :disabled="locked || !!proposal" @click="discard">退出编辑</button></div>
      </form>

      <form v-else-if="mode === 'evidence'" class="milestone-form" @submit.prevent="preview">
        <h4>选择已确认记录</h4><p class="muted small">仅列出同目标当前有效事实。用时未知或零都可作为成果说明。</p>
        <p v-if="current?.status === 'accepted'" class="muted small">{{ acceptedEditNotice }}</p>
        <p v-if="!factsTotal && !loading">还没有可用依据。到成长记录核对目标后，再返回继续。</p>
        <div v-for="fact in facts" :key="fact.fact_id" class="milestone-candidate"><label class="milestone-checkbox"><input type="checkbox" :checked="picked.some(item => item.fact_id === fact.fact_id)" :disabled="locked || (picked.length >= 50 && !picked.some(item => item.fact_id === fact.fact_id))" @change="choose(fact, ($event.target as HTMLInputElement).checked)"><span>{{ fact.statement }}</span></label><p class="muted small">{{ fact.occurred_on ?? '日期未知' }} · {{ minutes(fact.duration_minutes) }}</p><button type="button" class="text-button" :disabled="locked" @click="showSource(fact.record_id)">查看候选原文</button></div>
        <nav v-if="factsTotal > 7" class="milestone-pager" aria-label="候选依据分页"><button type="button" :disabled="locked || !factsPage" @click="changePage('facts', -1)">上一页候选</button><span>{{ factsPage + 1 }} / {{ Math.ceil(factsTotal / 7) }}</span><button type="button" :disabled="locked || (factsPage + 1) * 7 >= factsTotal" @click="changePage('facts', 1)">下一页候选</button></nav>
        <h4>本阶段依据（{{ picked.length }} / 50）</h4><p v-if="!picked.length" class="muted small">当前未选择。确认空列表会移除当前关联，原文和历史仍保留。</p>
        <div v-for="item in visiblePicked" :key="item.fact_id" class="milestone-picked"><label>成果说明<textarea v-model="item.achievement" maxlength="2000" rows="2" required :disabled="locked" @input="markDirty" /></label><label>仍未完成的部分（可选）<textarea v-model="item.unfinished" maxlength="2000" rows="2" :disabled="locked" @input="markDirty" /></label><button type="button" class="text-button" :disabled="locked" @click="picked=picked.filter(value => value.fact_id !== item.fact_id); selectedPage=0; markDirty()">移除此依据</button></div>
        <nav v-if="picked.length > 7" class="milestone-pager" aria-label="所选依据分页"><button type="button" :disabled="locked || !selectedPage" @click="selectedPage--">上一页所选</button><span>{{ selectedPage + 1 }} / {{ Math.ceil(picked.length / 7) }}</span><button type="button" :disabled="locked || (selectedPage + 1) * 7 >= picked.length" @click="selectedPage++">下一页所选</button></nav>
        <div class="milestone-actions"><button class="primary" :disabled="locked">预览记录关联</button><button type="button" :disabled="locked || !!proposal" @click="discard">退出编辑</button></div>
      </form>

      <form v-else-if="mode === 'review' && current" class="milestone-form" @submit.prevent="preview">
        <p>阶段标准：{{ current.acceptance_criteria }}</p>
        <p v-if="decision === 'accepted'" class="muted small">请对照记录依据判断成果是否符合标准，仍未完成的事项会完整保留在预览中。</p>
        <label>{{ decision === 'accepted' ? '验收说明' : '重新打开的原因' }}<textarea v-model="note" maxlength="2000" rows="3" required :disabled="locked" @input="markDirty" /></label>
        <label v-if="decision === 'accepted'" class="milestone-checkbox"><input v-model="criteriaMet" type="checkbox" required :disabled="locked" @change="markDirty"><span>已亲自核对，符合阶段标准</span></label>
        <div class="milestone-actions"><button class="primary" :disabled="locked">{{ decision === 'accepted' ? '预览独立验收' : '预览重新打开' }}</button><button type="button" :disabled="locked || !!proposal" @click="discard">退出编辑</button></div>
      </form>

      <template v-else-if="mode === 'preview' && option">
        <p class="milestone-state">{{ option.changes.operation === 'definition' ? '阶段标准待确认' : option.changes.operation === 'evidence' ? '记录关联待确认' : decision === 'accepted' ? '独立验收待确认' : '重新打开待确认' }}</p>
        <p v-if="current?.status === 'accepted' && option.changes.operation !== 'review'" class="muted small">{{ acceptedEditNotice }}</p>
        <dl class="milestone-definition"><dt>阶段名称</dt><dd>{{ option.impact.after.definition.title }}</dd><dt>预期成果</dt><dd>{{ option.impact.after.definition.expected_outcome }}</dd><dt>验收标准</dt><dd>{{ option.impact.after.definition.acceptance_criteria }}</dd><dt>期限</dt><dd>{{ option.impact.after.definition.due_on ?? '未设置' }}</dd></dl>
        <details v-if="option.impact.before && option.changes.operation !== 'review'" class="milestone-history"><summary>查看原标准与依据</summary><p>{{ option.impact.before.definition.title }}：{{ option.impact.before.definition.expected_outcome }}</p><p>原标准：{{ option.impact.before.definition.acceptance_criteria }}</p><p>原期限：{{ option.impact.before.definition.due_on ?? '未设置' }}</p><p>原依据 {{ option.impact.before.evidence.length }} 条，本次 {{ option.impact.after.evidence.length }} 条。</p><ul class="milestone-evidence"><li v-for="item in option.impact.before.evidence.slice(beforeEvidencePage * 7, beforeEvidencePage * 7 + 7)" :key="item.fact_id"><strong>{{ item.achievement }}</strong><p>原未完成事项：{{ item.unfinished || '未注明' }}</p><button class="text-button" :disabled="locked" @click="showSource(item.record_id)">查看原关联依据</button></li></ul><nav v-if="option.impact.before.evidence.length > 7" class="milestone-pager" aria-label="原依据分页"><button :disabled="locked || !beforeEvidencePage" @click="beforeEvidencePage--">上一页原依据</button><span>{{ beforeEvidencePage + 1 }} / {{ Math.ceil(option.impact.before.evidence.length / 7) }}</span><button :disabled="locked || (beforeEvidencePage + 1) * 7 >= option.impact.before.evidence.length" @click="beforeEvidencePage++">下一页原依据</button></nav></details>
        <p v-if="option.changes.operation === 'review'">{{ decision === 'accepted' ? '验收说明' : '重开原因' }}：{{ note }}</p>
        <h4>本次依据（{{ option.impact.after.evidence.length }}）</h4>
        <ul class="milestone-evidence"><li v-for="item in option.impact.after.evidence.slice(evidencePage * 7, evidencePage * 7 + 7)" :key="item.fact_id"><strong>{{ item.achievement }}</strong><p>仍未完成：{{ item.unfinished || '未注明' }}</p><p class="muted small">{{ minutes(item.duration_minutes) }}{{ !item.source_valid ? ' · 来源需复核' : '' }}</p><button class="text-button" :disabled="locked" @click="showSource(item.record_id)">查看预览原文</button></li></ul>
        <nav v-if="option.impact.after.evidence.length > 7" class="milestone-pager" aria-label="预览依据分页"><button :disabled="locked || !evidencePage" @click="evidencePage--">上一页预览依据</button><span>{{ evidencePage + 1 }} / {{ Math.ceil(option.impact.after.evidence.length / 7) }}</span><button :disabled="locked || (evidencePage + 1) * 7 >= option.impact.after.evidence.length" @click="evidencePage++">下一页预览依据</button></nav>
        <p class="muted small">本次仅保存阶段操作。任务状态、实际分钟、目标验收、预算与计划保持原样。</p>
        <div class="milestone-actions"><button class="primary" :disabled="locked || stale || proposal?.state !== 'pending'" @click="confirm">确认阶段操作</button><button :disabled="locked" @click="mode=editMode">修改内容</button><button :disabled="locked" @click="reject">放弃阶段预览</button></div>
      </template>

      <template v-else-if="mode === 'source' && source">
        <button class="text-button" :disabled="locked" @click="mode=sourceReturn; focusHeading()">返回阶段核对</button>
        <p class="muted small">{{ source.record.occurred_on ?? '日期未知' }}{{ source.record.superseded_by_id ? ' · 历史原文，已有新版本' : ' · 当前原文' }}</p>
        <p class="milestone-raw">{{ source.record.raw_text }}</p>
        <p v-if="source.record.confirmed_fact">当时核对：{{ source.record.confirmed_fact.statement }}</p>
        <div class="milestone-actions"><button v-if="source.record.supersedes_record_id" :disabled="locked" @click="showSource(source.record.supersedes_record_id, true)">查看上一版原文</button><button v-if="source.record.superseded_by_id" :disabled="locked" @click="showSource(source.record.superseded_by_id, true)">查看下一版原文</button></div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.milestone-workspace { border-top: 1px solid var(--line); margin-top: 32px; padding-top: 20px; }
.milestone-toggle { font-size: 15px; font-weight: 600; }
.milestone-content { margin-top: 24px; max-width: 72ch; overflow-wrap: anywhere; }
h3 { font-size: 20px; margin: 0 0 16px; }
h4 { font-size: 16px; margin: 28px 0 12px; }
.milestone-list, .milestone-evidence { list-style: none; margin: 16px 0; padding: 0; }
.milestone-list li, .milestone-evidence li, .milestone-candidate, .milestone-picked { border-bottom: 1px solid var(--line); padding: 16px 0; }
.milestone-list li > span { display: block; margin-top: 8px; font-size: 13px; color: var(--muted); }
.milestone-evidence p { margin: 8px 0; white-space: pre-wrap; }
.milestone-definition { margin: 20px 0; }
.milestone-definition dt { color: var(--muted); font-size: 13px; margin-top: 16px; }
.milestone-definition dd { margin: 4px 0 0; white-space: pre-wrap; }
.milestone-actions, .milestone-pager { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin: 20px 0; }
.milestone-pager { font-size: 13px; }
.milestone-pager button { padding: 8px 12px; }
.milestone-state { font-weight: 600; }
.milestone-warning { color: var(--danger); font-size: 14px; }
.milestone-notice { color: var(--positive); }
.milestone-history { border-bottom: 1px solid var(--line); padding: 16px 0; }
.milestone-history summary { cursor: pointer; font-weight: 600; }
.milestone-history summary:focus-visible { outline: 3px solid var(--accent); outline-offset: 4px; }
.milestone-form { margin-top: 24px; }
.milestone-checkbox { flex-direction: row; align-items: flex-start; gap: 12px; margin: 0; font-weight: 400; }
.milestone-checkbox input { width: 18px; height: 18px; min-height: 18px; flex-shrink: 0; margin-top: 3px; accent-color: var(--accent); }
.milestone-raw { white-space: pre-wrap; padding: 20px 0; border-block: 1px solid var(--line); }
@media (max-width: 720px) { .milestone-content { max-width: 100%; } .milestone-actions button { flex: 1 1 140px; } }
</style>
