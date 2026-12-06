<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiError, commandSender } from '../api'
import type { Artifact, ExportScope, MaintenanceListing, RestorePreview, RestoreResult } from '../data-maintenance-api'
import {
  DEFINITIVE_CONFIRM_ERRORS, EXPORT_SCOPES, artifactKindLabel, countLabel, countLabels,
  downloadArtifact, formatBytes, maintenanceErrorText, maintenanceListing, restoreConfirm,
  restorePreview, restoreStatus,
} from '../data-maintenance-api'

// 数据管理面板（R1 §3.3）：可读导出 / 完整备份 / 从备份恢复三段原生工作面。
// 初始无选择、无文件；所选文件只在组件内存；恢复成功 emit restored，
// 由根组件卸载整个旧工作区。
// 交互保护：
// - 确认结果未知时显式留存 {operationId,key,body}，只允许查询同一次恢复；
//   只有 status=ready 才可用原请求重试。未知期间禁止换页/返回/换文件/放弃/
//   生成其他文件，且 focus/revision/active/迟到响应不得清掉未知命令。
// - blur/focus 均作废在途与已有预览；响应须核对同文件引用/请求 id/代次/
//   active/资料版本后才接纳。
interface ConfirmCommand {
  operationId: string
  key: string
  body: {
    request_digest: string; expected_revision: number
    acknowledge_replace: true; acknowledge_history: true
  }
}

const props = defineProps<{ active: boolean; revision: number }>()
const emit = defineEmits<{
  busy: [boolean]
  draft: [boolean]
  preview: [boolean]
  restored: [RestoreResult]
  back: []
}>()

const tab = ref<'export' | 'backup' | 'restore'>('export')
const error = ref(''), notice = ref('')
const pending = ref(new Set<symbol>())
const busy = computed(() => pending.value.size > 0)
watch(busy, value => emit('busy', value), { immediate: true, flush: 'sync' })

// 成品列表；listing.revision 是最近一次核对的资料版本。
const listing = ref<MaintenanceListing | null>(null)
const listingError = ref('')
let listGen = 0
function latestRevision(): number {
  return Math.max(props.revision, listing.value?.revision ?? 0)
}

// 恢复流程
const restoreFile = ref<File | null>(null)
const previewData = ref<RestorePreview | null>(null)
const ackReplace = ref(false), ackHistory = ref(false)
const statusMessage = ref('')
const confirmAttempt = ref<ConfirmCommand | null>(null)
const retryReady = ref(false)
let previewGen = 0, confirmGen = 0

const exportSelected = ref(new Set<ExportScope>())
// commandSender：内容变化才换 key；失败后保留原 key/body 重试，成功后复位。
const exportSender = commandSender(), backupSender = commandSender()

const draft = computed(() => restoreFile.value !== null)
const showingPreview = computed(() => previewData.value !== null)
const locked = computed(() => confirmAttempt.value !== null)
watch(draft, value => emit('draft', value), { immediate: true, flush: 'sync' })
watch(showingPreview, value => emit('preview', value), { immediate: true, flush: 'sync' })

function beginOp(): symbol | null {
  if (busy.value) return null
  const id = Symbol('op')
  pending.value.add(id)
  error.value = ''
  return id
}
function endOp(id: symbol | null) {
  if (id !== null) pending.value.delete(id)
}

async function run(action: () => Promise<void>) {
  const id = beginOp()
  if (id === null) return
  try { await action() }
  catch (cause) { if (props.active) error.value = maintenanceErrorText(cause) }
  finally { endOp(id) }
}

// 作废在途/已有预览；未知命令身份不受影响。
function invalidatePreview() {
  ++previewGen
  previewData.value = null
  ackReplace.value = false
  ackHistory.value = false
}

async function loadListing(page = 1) {
  const gen = ++listGen
  try {
    const data = await maintenanceListing(page)
    if (gen !== listGen || !props.active) return
    listing.value = data
    listingError.value = ''
  }
  catch (cause) {
    if (gen === listGen && props.active) listingError.value = maintenanceErrorText(cause)
  }
}

watch(() => props.active, active => {
  // 未知命令与已选文件跨失活保留；只作废在途响应并刷新列表。
  ++previewGen
  ++confirmGen
  if (active && !locked.value) void loadListing(listing.value?.page ?? 1)
}, { immediate: true })
watch(() => props.revision, () => {
  invalidatePreview()
  if (props.active && !locked.value) void loadListing(listing.value?.page ?? 1)
})
function onBlur() { invalidatePreview() }
function onFocus() {
  invalidatePreview()
  if (props.active && !locked.value) void loadListing(listing.value?.page ?? 1)
}
onMounted(() => {
  window.addEventListener('focus', onFocus)
  window.addEventListener('blur', onBlur)
})
onBeforeUnmount(() => {
  window.removeEventListener('focus', onFocus)
  window.removeEventListener('blur', onBlur)
})

function pickFile(event: Event) {
  if (locked.value) return // 未知结果期间不允许换文件绕过
  const input = event.target as HTMLInputElement
  const picked = input.files?.[0] ?? null
  input.value = ''
  restoreFile.value = picked
  invalidatePreview()
}

function switchTab(target: 'export' | 'backup' | 'restore') {
  if (locked.value || busy.value) return
  tab.value = target
}

function isHex64(value: string): boolean {
  return /^[0-9a-f]{64}$/.test(value)
}

async function verifyFile() {
  const file = restoreFile.value
  if (!file || busy.value || locked.value) return
  await run(async () => {
    const gen = ++previewGen
    const requestId = crypto.randomUUID()
    const capturedRevision = latestRevision()
    const data = await restorePreview(file, requestId, capturedRevision)
    if (gen !== previewGen || !props.active || restoreFile.value !== file
      || latestRevision() !== capturedRevision) return
    // 请求身份核对：operation_id 即本轮 request_id，版本与摘要一致才可确认。
    const problem = data.operation_id !== requestId ? '校验响应与本轮请求不一致。'
      : data.revision !== capturedRevision || data.live.revision !== capturedRevision
        ? '校验期间资料已变化，请重新校验。'
        : data.candidate_digest !== data.backup.content_digest || !isHex64(data.candidate_digest)
          ? '校验结果摘要不完整，请重新校验。'
          : !isHex64(data.request_digest) || !isHex64(data.live.content_digest)
            ? '校验结果未能完整核对，请重新校验。'
            : ''
    if (problem) {
      error.value = problem
      return
    }
    previewData.value = data
    statusMessage.value = ''
    notice.value = ''
  })
}

function toggleScope(scope: ExportScope) {
  if (busy.value || locked.value) return
  const next = new Set(exportSelected.value)
  if (next.has(scope)) next.delete(scope)
  else next.add(scope)
  exportSelected.value = next
}

async function startExport() {
  if (!exportSelected.value.size || busy.value || locked.value) return
  await run(async () => {
    await exportSender('/api/maintenance/export', {
      scopes: [...exportSelected.value], expected_revision: latestRevision(),
    })
    notice.value = '导出已生成，可在下方列表下载；同一操作重试只会得到同一份文件。'
    await loadListing(1)
  })
}

async function startBackup() {
  if (busy.value || locked.value) return
  await run(async () => {
    await backupSender('/api/maintenance/backup', { expected_revision: latestRevision() })
    notice.value = '完整备份已生成，可在下方列表下载；同一操作重试只会得到同一份文件。'
    await loadListing(1)
  })
}

async function download(artifact: Artifact) {
  await run(async () => {
    const { blob, filename } = await downloadArtifact(artifact.id)
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = filename
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    // 释放延后到浏览器已接收下载，避免过早回收。
    setTimeout(() => URL.revokeObjectURL(url), 10000)
    notice.value = '已开始下载。'
  })
}

function acceptApplied(result: RestoreResult) {
  confirmAttempt.value = null
  retryReady.value = false
  emit('restored', result)
}

// 服务端已裁定未生效：预览作废须重新校验（未知命令身份一并清除）。
function handleDefinitiveFailure(message: string) {
  confirmAttempt.value = null
  retryReady.value = false
  invalidatePreview()
  statusMessage.value = '这次恢复没有生效。请重新校验备份，核对后再确认。'
  error.value = message
}

async function sendConfirm(attempt: ConfirmCommand) {
  confirmAttempt.value = attempt
  retryReady.value = false
  const gen = ++confirmGen
  try {
    const result = await restoreConfirm(attempt.operationId, attempt.body, attempt.key)
    if (gen !== confirmGen || !props.active) return
    if (result.operation_id !== attempt.operationId || result.state !== 'applied') {
      throw new Error('Restore result identity mismatch')
    }
    acceptApplied(result)
  }
  catch (cause) {
    if (gen !== confirmGen || !props.active) return
    const code = cause instanceof ApiError ? cause.code : ''
    const message = maintenanceErrorText(cause)
    if (code === 'MAINTENANCE_STATE_INVALID') {
      // 回执无法核对：继续查询，不宣称资料没恢复。
      confirmAttempt.value = attempt
      retryReady.value = false
      statusMessage.value = '服务端暂时无法核对这次恢复的回执，请点击“查询这次恢复”继续查明。'
      return
    }
    if (code && DEFINITIVE_CONFIRM_ERRORS.has(code)) {
      handleDefinitiveFailure(message)
      return
    }
    // 响应未知：保留原 key/body，只允许查询同一次恢复。
    confirmAttempt.value = attempt
    retryReady.value = false
    statusMessage.value = '确认结果未知。不要重复恢复，请点击“查询这次恢复”查明结果。'
  }
}

async function confirmRestore() {
  const data = previewData.value
  if (!data || !ackReplace.value || !ackHistory.value || busy.value || locked.value) return
  if (Date.parse(data.expires_at) <= Date.now()) {
    error.value = '预览已过期，请重新校验备份后再确认。'
    return
  }
  await run(async () => {
    await sendConfirm({
      operationId: data.operation_id,
      key: crypto.randomUUID(),
      body: {
        request_digest: data.request_digest,
        expected_revision: data.revision,
        acknowledge_replace: true,
        acknowledge_history: true,
      },
    })
  })
}

async function retryConfirm() {
  const attempt = confirmAttempt.value
  if (!attempt || !retryReady.value || busy.value) return
  await run(() => sendConfirm(attempt))
}

async function queryRestoreStatus() {
  const attempt = confirmAttempt.value
  if (!attempt || busy.value) return
  await run(async () => {
    const gen = ++confirmGen
    retryReady.value = false
    try {
      const state = await restoreStatus(attempt.operationId)
      if (gen !== confirmGen || !props.active) return
      if (state.operation_id !== attempt.operationId
        || (state.result && state.result.operation_id !== attempt.operationId)) {
        retryReady.value = false
        statusMessage.value = '查询结果与这次恢复不一致，请继续查询同一次操作。'
        return
      }
      statusMessage.value = state.message
      if (state.state === 'applied' && state.result) {
        acceptApplied(state.result)
        return
      }
      if (state.state === 'ready') {
        retryReady.value = true
        statusMessage.value = '确认尚未生效，可以用原请求重试，或继续查询。'
        return
      }
      retryReady.value = false
      if (state.state === 'failed' || state.state === 'expired') {
        confirmAttempt.value = null
        invalidatePreview()
      }
    }
    catch (cause) {
      if (gen === confirmGen && props.active) {
        statusMessage.value = '查询未完成，请再次点击“查询这次恢复”。'
        error.value = maintenanceErrorText(cause)
      }
    }
  })
}

// 预览过期需要可见状态：低频心跳让过期判定随时间推进。
const tick = ref(0)
let ticker: number | undefined
onMounted(() => { ticker = window.setInterval(() => { tick.value += 1 }, 15000) })
onBeforeUnmount(() => window.clearInterval(ticker))
const previewExpired = computed(() => {
  void tick.value
  return previewData.value ? Date.parse(previewData.value.expires_at) <= Date.now() : false
})

const compareTables = countLabels().map(table => ({ table, label: countLabel(table) }))
function formatted(value: string) {
  return new Date(value).toLocaleString('zh-CN', { hour12: false })
}
</script>

<template>
  <section class="data-page" :aria-busy="busy" aria-label="数据管理">
    <div class="page-heading">
      <div>
        <p class="eyebrow">本机数据</p>
        <h1>数据管理</h1>
        <p class="muted">可读导出、完整备份与恢复都在本机完成；所有文件由你逐项选择。</p>
      </div>
      <button :disabled="busy || locked" @click="emit('back')">返回</button>
    </div>
    <p v-if="notice" class="feedback success" role="status">{{ notice }}</p>
    <p v-if="error" class="feedback error" role="alert">{{ error }}</p>

    <nav class="data-tabs" aria-label="数据管理分段">
      <button v-for="item in [
        { id: 'export', label: '可读导出' },
        { id: 'backup', label: '完整备份' },
        { id: 'restore', label: '从备份恢复' },
      ]" :key="item.id" :class="{ active: tab === item.id }" :aria-pressed="tab === item.id"
        :disabled="busy || locked" @click="switchTab(item.id as typeof tab)">{{ item.label }}</button>
    </nav>
    <p v-if="locked" class="locked-note" role="status">
      有一笔恢复的结果尚未查明；查明前不能切换分段、返回、更换文件或生成其他文件。
    </p>

    <section v-if="tab === 'export' && !locked" class="data-section" aria-label="可读导出">
      <h2>可读导出</h2>
      <p class="muted small">生成供阅读与迁移参考的 JSON 文件。它不是可恢复备份，不含操作历史或凭据。</p>
      <div class="scope-list">
        <label v-for="scope in EXPORT_SCOPES" :key="scope.id" class="scope-row">
          <input type="checkbox" :checked="exportSelected.has(scope.id)" :disabled="busy"
            @change="toggleScope(scope.id)" />
          <span><strong>{{ scope.label }}</strong><em class="muted small">{{ scope.hint }}</em></span>
        </label>
      </div>
      <button class="primary" :disabled="busy || !exportSelected.size" @click="startExport">
        {{ busy ? '正在生成…' : `导出所选（${exportSelected.size} 类）` }}
      </button>
      <p class="muted small">未选择任何类别时不会生成文件。</p>
    </section>

    <section v-else-if="tab === 'backup' && !locked" class="data-section" aria-label="完整备份">
      <h2>完整备份</h2>
      <p class="muted small">把当前全部资料保存为一个压缩包，内含资料库和一份校验清单，可用于以后恢复。备份包含私人资料，请妥善保管。</p>
      <button class="primary" :disabled="busy" @click="startBackup">
        {{ busy ? '正在备份…' : '创建完整备份' }}
      </button>
      <p class="muted small">备份在服务运行时生成，完成后可在下方列表下载；成品会持久保留。</p>
    </section>

    <section v-else class="data-section" aria-label="从备份恢复">
      <h2>从备份恢复</h2>
      <p class="muted small">选择本机的备份压缩包，先校验再确认。所选文件只在当前页面内存中，不会自动上传或保存。</p>

      <div class="file-row">
        <input type="file" accept=".zip" :disabled="busy || locked" @change="pickFile" />
        <button v-if="restoreFile" class="text-button" :disabled="busy || locked"
          @click="restoreFile = null; invalidatePreview()">
          移除所选文件
        </button>
      </div>
      <p v-if="restoreFile" class="muted small">已选择：{{ restoreFile.name }}（{{ formatBytes(restoreFile.size) }}）</p>

      <button class="primary" :disabled="busy || !restoreFile || locked" @click="verifyFile">
        {{ busy && !previewData ? '正在校验…' : '校验此备份' }}
      </button>
      <p v-if="!restoreFile" class="muted small">初始未选择任何文件；请先选择要校验的备份。</p>

      <div v-if="previewData" class="restore-basis">
        <h3>校验结果</h3>
        <p v-if="previewData.upgrade_from !== null" class="upgrade-note">
          备份来自旧版本，已在暂存副本完成升级，可正常恢复；上传的原件未改动。
        </p>
        <table class="compare-table">
          <thead><tr><th scope="col">条目</th><th scope="col">备份里</th><th scope="col">当前资料</th></tr></thead>
          <tbody>
            <tr><th scope="row">资料版本</th><td>{{ previewData.backup.revision }}</td><td>{{ previewData.live.revision }}</td></tr>
            <tr v-for="entry in compareTables" :key="entry.table">
              <th scope="row">{{ entry.label }}</th>
              <td>{{ previewData.backup.counts[entry.table] ?? '—' }}</td>
              <td>{{ previewData.live.counts[entry.table] ?? '—' }}</td>
            </tr>
          </tbody>
        </table>
        <p v-if="previewExpired" class="expired-note" role="status">此预览已过期，请重新校验备份后再确认。</p>
        <p v-else class="muted small">预览有效期至 {{ formatted(previewData.expires_at) }}；过期后需重新校验。</p>
        <div class="warnings">
          <p v-for="warning in previewData.warnings" :key="warning">{{ warning }}</p>
        </div>
        <fieldset class="ack-fieldset" :disabled="busy || !!confirmAttempt || previewExpired">
          <label class="ack-row"><input v-model="ackReplace" type="checkbox" />
            我了解恢复将整体覆盖当前全部资料，不能合并或只恢复一部分。</label>
          <label class="ack-row"><input v-model="ackHistory" type="checkbox" />
            我了解备份之后的修改会被覆盖，其中被删除的内容（含隐私删除）可能重新出现。</label>
        </fieldset>
        <div class="secondary-actions">
          <button class="primary" :disabled="busy || previewExpired || !ackReplace || !ackHistory || !!confirmAttempt"
            @click="confirmRestore">确认恢复</button>
          <button :disabled="busy || !!confirmAttempt" @click="invalidatePreview(); statusMessage = '已放弃本次预览，请重新校验后再确认。'">
            放弃这次预览
          </button>
        </div>
      </div>

      <div v-if="confirmAttempt" class="unknown-panel" role="status">
        <p><strong>这次恢复的结果尚未查明。</strong>系统已保留原始确认请求；在查明之前，不能换文件、放弃或重复恢复。</p>
        <p v-if="statusMessage" class="muted small">{{ statusMessage }}</p>
        <div class="secondary-actions">
          <button :disabled="busy" @click="queryRestoreStatus">查询这次恢复</button>
          <button :disabled="busy || !retryReady" @click="retryConfirm">用原请求重试确认</button>
        </div>
        <p class="muted small">查询不会再次执行恢复；只有查明“尚未生效”后才能用原请求重试，结果为“已生效”时会自动进入恢复完成页面。</p>
      </div>
      <p v-else-if="statusMessage" class="muted small" role="status">{{ statusMessage }}</p>
    </section>

    <section class="data-section" aria-label="已生成的文件">
      <h2>已生成的文件</h2>
      <p v-if="listingError" class="muted small">{{ listingError }}</p>
      <p v-else-if="!listing" class="muted small">正在读取列表…</p>
      <template v-else>
        <p v-if="!listing.artifacts.length" class="muted small">还没有生成过导出、备份或安全副本。</p>
        <ul v-else class="artifact-list">
          <li v-for="artifact in listing.artifacts" :key="artifact.id">
            <div class="artifact-meta">
              <strong>{{ artifactKindLabel(artifact.kind) }}</strong>
              <span class="muted small">{{ artifact.filename }} · {{ formatBytes(artifact.size_bytes) }} ·
                {{ formatted(artifact.created_at) }}</span>
            </div>
            <button class="text-button" :disabled="busy" @click="download(artifact)">下载</button>
          </li>
        </ul>
        <div v-if="listing.total > listing.page_size" class="pager">
          <button class="text-button" :disabled="busy || listing.page <= 1"
            @click="loadListing(listing.page - 1)">上一页</button>
          <span class="muted small">第 {{ listing.page }} 页 / 共 {{ Math.ceil(listing.total / listing.page_size) }} 页（{{ listing.total }} 项）</span>
          <button class="text-button"
            :disabled="busy || listing.page >= Math.ceil(listing.total / listing.page_size)"
            @click="loadListing(listing.page + 1)">下一页</button>
        </div>
      </template>
    </section>
  </section>
</template>

<style scoped>
.data-page { max-width: 820px; }
.data-tabs { display: flex; flex-wrap: wrap; gap: 20px; border-bottom: 1px solid var(--line); margin: 4px 0 22px; }
.data-tabs button { border: 0; border-radius: 0; background: transparent; color: var(--muted); border-bottom: 2px solid transparent; padding: 8px 2px 10px; min-height: 40px; font-size: 14px; }
.data-tabs button:hover:not(:disabled) { background: transparent; color: var(--ink); }
.data-tabs button.active { color: var(--accent); border-bottom-color: var(--accent); font-weight: 600; }
.locked-note { padding: 10px 14px; background: var(--accent-soft); border: 1px solid var(--accent-line); border-radius: 8px; font-size: 13px; color: #204c9e; margin: 0 0 18px; }
.data-section { margin-bottom: 34px; }
.data-section h2 { font-size: 18px; margin-bottom: 6px; }
.data-section > .primary { margin-top: 12px; }
.scope-list { display: grid; gap: 8px; margin: 14px 0 4px; }
.scope-row { display: flex; flex-direction: row; align-items: baseline; gap: 10px; font-weight: 400; margin: 0; }
.scope-row input { width: auto; min-height: 0; }
.scope-row span { display: flex; flex-direction: column; gap: 2px; }
.scope-row em { font-style: normal; }
.file-row { display: flex; align-items: center; gap: 14px; margin: 14px 0 8px; flex-wrap: wrap; }
.file-row input[type="file"] { padding: 8px; }
.restore-basis { margin-top: 22px; border-top: 1px solid var(--line); padding-top: 18px; }
.restore-basis h3 { font-size: 15.5px; margin-bottom: 8px; }
.upgrade-note { padding: 10px 14px; background: var(--accent-soft); border: 1px solid var(--accent-line); border-radius: 8px; font-size: 13px; color: #204c9e; }
.compare-table { border-collapse: collapse; margin: 12px 0; min-width: 320px; }
.compare-table th, .compare-table td { border-bottom: 1px solid var(--line); text-align: left; padding: 7px 18px 7px 0; font-size: 13.5px; font-variant-numeric: tabular-nums; }
.compare-table thead th { color: var(--muted); font-weight: 550; font-size: 12.5px; }
.expired-note { padding: 10px 14px; background: var(--danger-soft, #fdf1f0); border: 1px solid #eec6c3; border-radius: 8px; font-size: 13.5px; margin: 12px 0; }
.warnings { margin: 14px 0; padding: 12px 16px; background: var(--danger-soft, #fdf1f0); border: 1px solid #eec6c3; border-radius: 9px; }
.warnings p { margin: 4px 0; font-size: 13.5px; }
.ack-fieldset { border: 0; padding: 0; margin: 14px 0; }
.ack-row { display: flex; flex-direction: row; align-items: baseline; gap: 10px; font-weight: 400; font-size: 13.5px; margin: 0 0 10px; }
.ack-row input { width: auto; min-height: 0; flex: 0 0 auto; }
.secondary-actions { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
.unknown-panel { margin-top: 18px; padding: 14px 16px; background: var(--accent-soft); border: 1px solid var(--accent-line); border-radius: 9px; }
.unknown-panel p { margin: 4px 0; }
.artifact-list { list-style: none; margin: 12px 0 0; padding: 0; }
.artifact-list li { display: flex; align-items: center; gap: 16px; justify-content: space-between; border-bottom: 1px solid var(--line); padding: 10px 0; }
.artifact-list .text-button { flex: 0 0 auto; min-width: 56px; min-height: 44px; white-space: nowrap; }
.artifact-meta { display: flex; flex-direction: column; gap: 3px; min-width: 0; overflow-wrap: anywhere; }
.pager { display: flex; align-items: center; gap: 18px; margin-top: 12px; }
</style>
