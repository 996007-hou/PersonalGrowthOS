<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ApiError, commandSender } from '../api'
import type { CalendarImportProposal } from '../calendar-import-api'
import type { ImportedEvent, TimeSource } from '../time-api'
import PdfTimetableImport from './PdfTimetableImport.vue'
import { datesBetween, plusDate } from '../calendar-plan'

const props = defineProps<{ sources: TimeSource[]; revision: number; selected: string; dirty: boolean; blocked: boolean; onSaved: (revision: number) => Promise<void> }>()
const emit = defineEmits<{ busy: [value: boolean]; preview: [value: boolean] }>()
const panel = ref<HTMLDetailsElement | null>(null), filePanel = ref<HTMLDetailsElement | null>(null)
const filename = ref(''), content = ref(''), name = ref('我的课表'), sourceId = ref('')
const kind = ref<TimeSource['kind']>('course'), from = ref(props.selected), until = ref(plusDate(props.selected, 27))
const mode = ref<'merge' | 'replace'>('merge'), complete = ref(false), floating = ref<'' | 'Asia/Shanghai' | 'UTC'>('')
const busy = ref(false), error = ref(''), notice = ref(''), stale = ref(false), proposal = ref<CalendarImportProposal | null>(null)
const fileFormat = ref<'ics' | 'pdf'>('ics'), pdfDraft = ref(false)
function setPdfDraft(value: boolean) { pdfDraft.value=value; emit('preview',value || !!proposal.value) }
function acceptPdf(payload: { filename: string; content: string }) {
  filename.value=payload.filename; content.value=payload.content; complete.value=false; sourceId.value=''; mode.value='merge'; invalidate()
  notice.value='已带入核对后的 PDF 课程，请再点击预览导入；尚未保存来源或改变日程。'
}
const page = ref(0), changesOnly = ref(false), send = commandSender()
const option = computed(() => proposal.value?.options[0])
const imports = computed(() => props.sources.filter(source => !!source.calendar))
const rows = computed(() => option.value?.impact.rows.filter(row => !changesOnly.value || row.change !== 'kept') ?? [])
const visible = computed(() => rows.value.slice(page.value * 7, page.value * 7 + 7))
const locked = computed(() => busy.value || props.blocked || props.dirty)
const invalid = computed(() => !datesBetween(from.value, until.value, 366).length ? '日期范围请填写 1–366 天。' : mode.value === 'replace' && !complete.value ? '替换范围前，请确认这份文件包含该范围的完整日程。' : !name.value.trim() ? '请填写来源名称。' : '')
const labels = { added: '新增', changed: '调整', cancelled: '取消', kept: '保持' }
const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
/* 同名课表按稳定ID区分：展示来源编号与范围，不按名称合并。 */
const shortId = (source: TimeSource) => (source.source_id ?? source.origin_key ?? '').replace(/^manual-/, '').slice(0, 8)
const timing = (event: ImportedEvent | null) => event ? event.local_date + ' · ' + (event.all_day ? '全天' : clock(event.start) + '–' + clock(event.end)) + (event.transparent ? ' · 不占用时间' : '') : '无安排'
function invalidate() { if (proposal.value) stale.value = true; notice.value = '' }
watch([name, sourceId, kind, from, until, mode, complete, floating], invalidate)
watch(changesOnly, () => { page.value = 0 })
watch(sourceId, value => { const source = imports.value.find(item => item.source_id === value); if (source) { name.value = source.name; kind.value = source.kind; floating.value = source.calendar?.floating_timezone ?? '' } })
watch(() => props.revision, () => { if (proposal.value) stale.value = true })
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; emit('busy', true); error.value = ''; notice.value = ''
  try { await action() } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '操作失败，文件和原日程已保留，请重试。'
    if (cause instanceof ApiError && cause.code === 'ENDPOINT_NOT_FOUND') error.value = '请载入新版本地服务后重试，文件仍保留。'
    if (cause instanceof ApiError && ['REVISION_CONFLICT', 'PROPOSAL_EXPIRED', 'PROPOSAL_NOT_PENDING', 'PROPOSAL_CONTENT_CHANGED'].includes(cause.code)) { stale.value = true; error.value += ' 可先放弃本次预览，再重新读取并核对。' }
  } finally { busy.value = false; emit('busy', false) }
}
async function selectFile(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file) return
  invalidate(); complete.value = false; content.value = ''; filename.value = file.name
  await run(async () => {
    if (!file.name.toLowerCase().endsWith('.ics') || file.size > 2 * 1024 * 1024) throw new Error('请选择不超过 2 MB 的 .ics 日历文件。')
    try { content.value = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()) }
    catch { throw new Error('文件不是有效的 UTF-8，请重新导出日历文件。') }
    notice.value = '文件已读取，请核对来源、范围和覆盖声明后生成预览。'
  })
}
async function prepare() {
  if (locked.value || invalid.value || !content.value) return
  await run(async () => {
    const result = await send<{ proposal: CalendarImportProposal }>('/api/calendar-import-proposals', {
      filename: filename.value, content: content.value, name: name.value.trim(), kind: kind.value,
      source_id: sourceId.value || null, from_date: from.value, until_date: until.value,
      mode: mode.value, complete_coverage: complete.value, floating_timezone: floating.value || null,
      expected_revision: props.revision, replaces_proposal_id: proposal.value?.id ?? null,
    })
    proposal.value = result.proposal; stale.value = false; page.value = 0; changesOnly.value = false; emit('preview', true)
    if (filePanel.value) filePanel.value.open = false
    await nextTick(); const heading = document.getElementById('calendar-import-review-title'); heading?.scrollIntoView({ block: 'start' }); heading?.focus({ preventScroll: true })
  })
}
async function confirm() {
  if (!proposal.value || !option.value || stale.value || proposal.value.state !== 'pending') return
  await run(async () => {
    const result = await send<{ revision: number }>('/api/proposals/' + proposal.value!.id + '/confirm', {
      option_id: option.value!.option_id, payload_digest: option.value!.payload_digest, expected_revision: proposal.value!.base_revision,
    })
    proposal.value = null; stale.value = false; emit('preview', pdfDraft.value)
    notice.value = '日程已保存，可以在上方周视图查看。目标与日期预算保持，时间变化可另行核对预算。'
    try { await props.onSaved(result.revision) }
    catch { notice.value += ' 刷新读取失败，请点击页面上的“重新读取”。' }
    if (panel.value) panel.value.open = false
    await nextTick(); const heading = document.getElementById('week-calendar-title'); heading?.scrollIntoView({ block: 'start' }); heading?.focus({ preventScroll: true })
  })
}
async function reject() {
  if (!proposal.value) return
  await run(async () => {
    try { await send('/api/proposals/' + proposal.value!.id + '/reject') }
    catch (cause) { if (!(cause instanceof ApiError && ['PROPOSAL_EXPIRED', 'PROPOSAL_NOT_PENDING'].includes(cause.code))) throw cause }
    proposal.value = null; stale.value = false; emit('preview', pdfDraft.value); notice.value = '已退出导入预览，原日程保持，文件输入仍保留。'
    if (filePanel.value) filePanel.value.open = true
  })
}
const directionContract = '<!-- THESIS: 一张周视图，按需导入并核对固定日程。 OWN-WORLD: A 深蓝导航、白色工作面、蓝色确认操作。 STORY: 文件与范围折叠，整份差异七项分页，确认后回到周视图。 FIRST VIEWPORT: 周安排保持主角，导入入口始终可见。 FORM: 普通分隔行，原与本次时间完整分行，手机同一流程，无身份分支。 -->'
</script>

<template>
  <div hidden v-html="directionContract"></div>
  <details ref="panel" class="calendar-import">
    <summary>导入课表或日历 <span>{{ proposal ? '有待核对预览' : '按需添加固定日程' }}</span></summary>
    <p class="import-intro">有课表就导入，没有就保持空白。课程、班表和个人日程共用这张周视图。</p>
    <p v-if="dirty" class="import-guidance">时间设置有未保存更改，请先核对并保存，再导入文件。</p>
    <p v-else-if="blocked" class="import-guidance">请先完成或放弃其他保存预览，再核对导入。</p>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="import-notice" role="status">{{ notice }}</p>
    <details ref="filePanel" class="import-file" open>
      <summary>文件与范围 <span>{{ filename || '选择 ICS 或 PDF 课表' }}</span></summary>
      <form @submit.prevent="prepare">
        <fieldset :disabled="locked">
          <div class="import-format" role="group" aria-label="课表文件类型"><button type="button" :aria-pressed="fileFormat==='ics'" @click="fileFormat='ics'">ICS 日历</button><button type="button" :aria-pressed="fileFormat==='pdf'" @click="fileFormat='pdf'">PDF 课表识别</button></div>
          <PdfTimetableImport v-show="fileFormat==='pdf'" :from="from" :until="until" :disabled="locked" @ready="acceptPdf" @busy="busy=$event; emit('busy',$event)" @draft="setPdfDraft" />
          <label v-show="fileFormat==='ics'" class="file-field">日历文件（.ics，最多 2 MB）<input type="file" accept=".ics,text/calendar" @change="selectFile"></label>
          <div class="import-fields">
            <label>保存到<select v-model="sourceId"><option value="">新增时间来源</option><option v-for="source in imports" :key="source.source_id!" :value="source.source_id">更新：{{ source.name }} · {{ source.from_date }} 起 · 编号 {{ shortId(source) }}</option></select></label>
            <label>来源名称<input v-model="name" required maxlength="160"></label>
            <label>日程类型<select v-model="kind" :disabled="!!sourceId"><option value="course">课程</option><option value="work">工作 / 班表</option><option value="rest">休息 / 个人</option></select></label>
            <label>未标时区的时间<select v-model="floating"><option value="">如文件包含，先提示我核对</option><option value="Asia/Shanghai">按北京时间解释</option><option value="UTC">按 UTC 解释，转北京时间显示</option></select></label>
            <label>导入开始日期<input v-model="from" type="date" required></label>
            <label>导入结束日期<input v-model="until" type="date" :min="from" required></label>
          </div>
          <label class="import-coverage"><input v-model="complete" type="checkbox"><span>我确认文件包含这个范围内的完整日程<small>不勾选也可导入已识别项目，空白日期保持覆盖待核对。</small></span></label>
          <label>更新方式<select v-model="mode"><option value="merge">合并更新：文件未出现的日程保留</option><option value="replace">替换所选范围：缺失的日程逐项取消</option></select></label>
          <p class="import-hint">仅替换明确选择的范围；范围外日程保持。已手工录入的课表可继续使用，文件不能凭名称自动关联。</p>
          <p v-if="invalid" class="inline-error">{{ invalid }}</p>
          <button type="submit" :class="{ primary: !proposal || stale }" :disabled="locked || !content || !!invalid">{{ busy ? '正在核对…' : proposal ? '重新核对导入' : '预览导入' }}</button>
        </fieldset>
      </form>
    </details>
    <section v-if="proposal" class="import-review">
      <h2 id="calendar-import-review-title" tabindex="-1">核对这次导入</h2>
      <p v-if="stale" class="import-guidance" role="status">文件、条件或已保存数据已变化。展开“文件与范围”重新核对后，才能确认。</p>
      <template v-else-if="option">
        <p><strong>{{ option.impact.source.name }}</strong> · {{ option.impact.source.existing ? '更新已有来源' : '新增来源' }}<br>{{ option.impact.from_date }} 至 {{ option.impact.until_date }} · {{ option.impact.mode === 'merge' ? '合并更新' : '替换所选范围' }}</p>
        <p class="import-counts">新增 {{ option.impact.counts.added }} · 调整 {{ option.impact.counts.changed }} · 取消 {{ option.impact.counts.cancelled }} · 保持 {{ option.impact.counts.kept }}</p>
        <p class="import-hint">{{ option.impact.complete_coverage ? '已声明本文件完整覆盖所选范围。' : '未声明完整覆盖，空白日期仍待核对。' }}{{ option.impact.outside_kept ? '范围外 '+option.impact.outside_kept+' 项保持。' : '' }}</p>
        <p v-if="option.impact.cache_changed" class="import-hint">日程时刻保持；本次只更新来源、覆盖或文件版本信息。</p>
        <p v-for="message in proposal.missing_fields" :key="message" class="import-notice">{{ message }}</p>
        <label class="changes-filter"><input v-model="changesOnly" type="checkbox" :disabled="busy">只看变化</label>
        <ol class="import-differences">
          <li v-for="row in visible" :key="(row.after || row.before)!.instance_key">
            <div class="difference-heading"><span :class="'change-'+row.change">{{ labels[row.change] }}</span><strong>{{ (row.after || row.before)!.title }}</strong></div>
            <div class="difference-time"><span>原安排</span><span>{{ timing(row.before) }}</span></div>
            <div class="difference-time"><span>本次</span><span>{{ row.after ? timing(row.after) : '取消这项安排' }}</span></div>
            <p v-if="(row.after || row.before)!.location" class="import-hint">{{ (row.after || row.before)!.location }}</p>
          </li>
        </ol>
        <p v-if="!rows.length" class="import-hint">{{ changesOnly ? '没有日程变化。' : '所选范围没有已识别日程，请核对文件与日期。' }}</p>
        <div v-if="rows.length" class="import-pagination">
          <button :disabled="busy || page === 0" aria-label="导入差异前七项" @click="page--">‹</button>
          <span>{{ page * 7 + 1 }}–{{ Math.min((page + 1) * 7, rows.length) }} / {{ rows.length }} 项</span>
          <button :disabled="busy || (page + 1) * 7 >= rows.length" aria-label="导入差异后七项" @click="page++">›</button>
        </div>
      </template>
      <div class="import-actions"><button :disabled="busy" @click="reject">放弃导入预览</button><button v-if="!stale && proposal.state === 'pending'" class="primary" :disabled="busy" @click="confirm">{{ option?.impact.source.existing ? '确认更新全部日程' : '确认导入全部日程' }}</button></div>
      <p class="import-hint">确认保存整份预览，分页和筛选只用于查看。已有目标、完成事实和日期预算保持；预览有效 30 分钟。</p>
    </section>
  </details>
</template>

<style scoped src="../calendar-import.css"></style>
