<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '../api'
import type { ContextCandidate, ContextPreview } from '../memory-context-api'

// 记忆上下文选择（R1 §5）：只从当前明确选中的 active 目标读取候选，默认零选、最多 5 条，
// 并绑定本次正文里的关联表达；切换目标或表达即清空旧 context，不伪造 scope。
const props = defineProps<{
  goalId: string | null
  revision: number
  expression: string
  active: boolean
  recordId?: string | null
  sourceGuardIds?: readonly string[]
}>()
const emit = defineEmits<{
  'update:context': [value: Record<string, unknown> | null]
  sourceGuardAdd: [payload: { record_id: string; read_id: string }]
  sourceGuardClear: [payload: { record_id: string; read_id: string }]
}>()

const items = ref<ContextCandidate[]>([])
const chosen = ref<string[]>([])
const round = ref<{ requestId: string; digest: string } | null>(null)
const loading = ref(false)
const error = ref('')
const eligible = computed(() => items.value.length)
// 每次读取一个代次 + 身份快照：晚到的旧响应既不能显示，也不能 emit。
const nonce = ref(0)
const offset = ref(0)
const more = ref<number | null>(null)
// 同一歧义组只能选一条：组内互斥，避免把两种相反说法一起送出去。
function groupOf(item: ContextCandidate) {
  return item.ambiguity?.group_id ?? null
}
const snapshot = ref<{ goalId: string | null; expression: string; revision: number } | null>(null)

const readId = ref<string | null>(null)
const guardedRecord = ref<string | null>(null)

function releaseGuard() {
  // 只有"最新一次成功回读"才解除 guard；失败/关闭/旧响应一律不解除。
  const record = guardedRecord.value
  const current = readId.value
  if (record && current) emit('sourceGuardClear', { record_id: record, read_id: current })
  guardedRecord.value = null
  readId.value = null
}

function currentIdentity() {
  return {
    goalId: props.goalId,
    expression: props.expression.trim().slice(0, 500),
    revision: props.revision,
  }
}

function reset() {
  // 晚到/失活/版本变化：彻底作废这一轮，loading 也要复位，别把按钮留在"读取中"。
  nonce.value += 1
  snapshot.value = null
  items.value = []
  chosen.value = []
  round.value = null
  more.value = null
  loading.value = false
  error.value = ''
  emit('update:context', null)
}

async function load() {
  const ticket = ++nonce.value
  snapshot.value = currentIdentity()
  items.value = []
  chosen.value = []
  round.value = null
  error.value = ''
  emit('update:context', null)
  if (!props.goalId || !props.expression.trim() || !props.active) return
  const requestId = crypto.randomUUID()
  if (props.recordId) {
    guardedRecord.value = props.recordId
    readId.value = requestId
    // 与完整选择器一致：add 永远在第一次读取之前。
    emit('sourceGuardAdd', { record_id: props.recordId, read_id: requestId })
  }
  loading.value = true
  try {
    const data = await api<ContextPreview>('/api/memory-context/preview', {
      request_id: requestId,
      goal_id: props.goalId,
      task_id: null,
      expression: props.expression.trim().slice(0, 500),
      expected_revision: props.revision,
      offset: 0,
      limit: 5,
    }, requestId)
    // 身份或代次已变（换目标/换正文/再次读取）→ 丢弃这次响应。
    const now = currentIdentity()
    const before = snapshot.value
    if (
      ticket !== nonce.value ||
      !before ||
      before.goalId !== now.goalId ||
      before.expression !== now.expression ||
      before.revision !== now.revision
    ) {
      return
    }
    items.value = data.items ?? []
    offset.value = items.value.length
    more.value = data.next_offset ?? null
    round.value = { requestId: data.request_id ?? requestId, digest: data.request_digest }
    if (readId.value === requestId) releaseGuard()
    if (!items.value.length) error.value = '这次正文没有可用的记忆候选。'
  } catch {
    if (ticket === nonce.value) {
      error.value = '记忆候选暂时无法读取；这不影响其它核对内容。'
    }
  } finally {
    if (ticket === nonce.value) loading.value = false
  }
}

async function loadMore() {
  if (more.value === null || !round.value || loading.value) return
  const ticket = nonce.value
  loading.value = true
  try {
    const data = await api<ContextPreview>('/api/memory-context/preview', {
      request_id: round.value.requestId,
      goal_id: props.goalId,
      task_id: null,
      expression: props.expression.trim().slice(0, 500),
      expected_revision: props.revision,
      offset: more.value,
      limit: 5,
    }, crypto.randomUUID())
    if (ticket !== nonce.value) return
    items.value = [...items.value, ...(data.items ?? [])]
    offset.value = items.value.length
    more.value = data.next_offset ?? null
  } catch {
    error.value = '继续读取候选失败；已显示的候选仍可使用。'
  } finally {
    loading.value = false
  }
}

function toggle(item: ContextCandidate) {
  const id = item.memory_id
  const group = groupOf(item)
  if (chosen.value.includes(id)) {
    chosen.value = chosen.value.filter(value => value !== id)
  } else if (group) {
    const siblings = items.value
      .filter(other => groupOf(other) === group)
      .map(other => other.memory_id)
    chosen.value = [...chosen.value.filter(value => !siblings.includes(value)), id]
  } else if (chosen.value.length >= 5) {
    error.value = '最多选择 5 条记忆。'
    return
  } else {
    chosen.value = [...chosen.value, id]
  }
  error.value = ''
  publish()
}

function publish() {
  const before = snapshot.value
  const now = currentIdentity()
  if (
    !round.value ||
    !before ||
    before.goalId !== now.goalId ||
    before.expression !== now.expression ||
    before.revision !== now.revision
  ) {
    emit('update:context', null)
    return
  }
  if (!props.goalId || !chosen.value.length) {
    emit('update:context', null)
    return
  }
  const selections = items.value
    .filter(item => chosen.value.includes(item.memory_id))
    .map(item => ({
      memory_id: item.memory_id,
      version: item.version,
      basis_digest: item.basis_digest,
      ambiguity_digest: item.ambiguity?.ambiguity_digest ?? null,
    }))
  emit('update:context', {
    request_id: round.value.requestId,
    goal_id: props.goalId,
    task_id: null,
    expression: props.expression.trim().slice(0, 500),
    expected_revision: props.revision,
    request_digest: round.value.digest,
    selections,
  })
}

watch(
  () => [props.goalId, props.expression.trim().slice(0, 500), props.revision, props.active],
  () => {
    // 失活或版本变化时旧选择立即失效；被 guard 挡住时不清 guard，由父层继续阻止发送。
    if (!props.active) {
      reset()
      return
    }
    reset()
  },
)
watch(() => props.sourceGuardIds, ids => {
  // 父层已把这批 guard 记在外部（例如完整选择器），本组件只提示，不重复清除。
  if (ids && ids.length && !chosen.value.length) {
    error.value = '还有来源核对未完成；在选择器里完成前不能发送。'
  }
})
</script>

<template>
  <section class="memory-picker">
    <p class="muted small">可选记忆（默认不选；最多 5 条，切换目标会清空）</p>
    <button type="button" :disabled="loading || !props.goalId || !props.active" @click="load">
      {{ loading ? '读取中…' : '读取这条正文可用的记忆' }}
    </button>
    <p v-if="!props.active" class="muted small">这一页当前不在前台，候选已失效。</p>
    <p v-else-if="props.sourceGuardIds?.length" class="muted small">
      还有来源核对未完成（{{ props.sourceGuardIds.length }} 条），完成后才能发送。
    </p>
    <p v-if="!props.goalId" class="muted small">先选择一个明确的目标，才会读取该目标的记忆。</p>
    <p v-else-if="error" class="muted small">{{ error }}</p>
    <p v-else-if="eligible === 0" class="muted small">尚未读取候选。</p>
    <ul v-if="items.length">
      <li v-for="item in items" :key="item.memory_id">
        <label>
          <input type="checkbox" :checked="chosen.includes(item.memory_id)" @change="toggle(item)" />
          v{{ item.version }} · {{ item.content }}
        </label>
      </li>
    </ul>
    <button v-if="more !== null" type="button" :disabled="loading" @click="loadMore">继续读取更多候选</button>
    <p v-if="chosen.length" class="muted small">已选 {{ chosen.length }} 条（同一歧义组只能选一条）；采用前会再校验一次。</p>
  </section>
</template>

<style scoped>
.memory-picker { margin: 8px 0; }
.memory-picker ul { margin: 6px 0; padding-left: 18px; font-size: 13px; }
.muted { color: var(--muted); }
.small { font-size: 12px; }
</style>
