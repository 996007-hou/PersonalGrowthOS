<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { CredentialStatus } from '../ai-api'
import { aiErrorText, clearCredential, credentialStatus, isDefinitiveAiError, saveCredential } from '../ai-api'

// H02 本机凭据表单（复用 1d0a68c 的 R1 实现并修正）：
// - 保存请求发出前就清空输入，失败也不保留 Key。
// - 结果未知（含 503）只允许查询当前状态（GET），绝不自动重发上次的 Key。
// - 明确拒绝（409 代次冲突 / 422 缺 Key 或非法 / 校验失败）显示固定文案，不再提示"未知"。
// - 失活、代次变化、组件卸载都清空未发送的 Key 草稿。
// - Key 永不回显、不进 localStorage/sessionStorage/日志/错误。
// - 自身忙碌状态上报父组件，父组件 busy 必须包含它，避免 finally 误以为已空闲。
const props = defineProps<{
  generation: string | null
  supported: boolean
  active: boolean
  busy: boolean
}>()
const emit = defineEmits<{ change: [CredentialStatus]; working: [boolean] }>()

const keyInput = ref('')
const errorText = ref('')
const notice = ref('')
const working = ref(false)
// 本表单自己操作产生的代次：它引起的代次变化不得清掉本次成功/未知提示。
const ownGeneration = ref<string | null>(null)

const hasInput = computed(() => keyInput.value.length > 0)
const blocked = computed(() => working.value || props.busy || !props.supported || !props.active)

function setWorking(next: boolean) {
  if (working.value === next) return
  working.value = next
  emit('working', next)
}

function clearDraft() {
  keyInput.value = ''
}

function resetMessages() {
  errorText.value = ''
  notice.value = ''
}

// 失活：草稿与提示一起失效。
// 代次变化：只让未发送的草稿失效；没有草稿就保留现有提示（本次保存成功/未知需要留存）。
// 自身操作引起的代次变化（ownGeneration 命中）：保留本次提示，不动它。
watch(
  () => [props.active, props.generation] as const,
  ([active, generation], previous) => {
    const previousActive = previous?.[0]
    if (!active) {
      clearDraft()
      resetMessages()
      return
    }
    if (previousActive === false) return // 刚从失活恢复：没有草稿可清
    const ownChange = ownGeneration.value !== null && generation === ownGeneration.value
    ownGeneration.value = null
    const hadUnsentDraft = keyInput.value.length > 0
    clearDraft()
    if (ownChange) return // 自己刚保存/清除/刷新出来的代次：保留本次提示
    if (hadUnsentDraft) {
      resetMessages()
      notice.value = '本机凭据代次已变化，未发送的输入已清空；请重新粘贴后再保存。'
    }
  },
)

onBeforeUnmount(() => {
  clearDraft()
  resetMessages()
  if (working.value) setWorking(false)
})

function requireGeneration(action: string): string | null {
  if (props.generation === null) {
    errorText.value = `还没有读到当前凭据代次，请先刷新设置再${action}。`
    return null
  }
  return props.generation
}

async function refreshStatusAfterUnknown(prefix: string) {
  try {
    const status = await credentialStatus()
    ownGeneration.value = status.credential_generation
    emit('change', status)
    errorText.value = `${prefix}未确认。已按当前本机状态重新读取，请以这里显示的状态为准。`
  } catch {
    errorText.value = `${prefix}未确认。请不要重复粘贴；回到本页时以当前状态读数为准。`
  }
}

async function submitKey() {
  if (blocked.value || !hasInput.value) return
  const generation = requireGeneration('保存')
  if (generation === null) return
  resetMessages()
  const submitted = keyInput.value
  keyInput.value = '' // 发送前即清空：失败或未知都不把 Key 留在界面里
  setWorking(true)
  try {
    const status = await saveCredential(submitted, generation)
    notice.value = '凭据已保存到本机安全存储；保存不会发送任何模型请求，也不代表在线调用已连通。'
    ownGeneration.value = status.credential_generation
    emit('change', status)
  } catch (cause) {
    if (isDefinitiveAiError(cause)) {
      errorText.value = aiErrorText(cause)
    } else {
      // 未知（含 503 / 网络中断）：只读状态，不重发。
      await refreshStatusAfterUnknown('保存')
    }
  } finally {
    setWorking(false)
  }
}

async function removeKey() {
  if (blocked.value) return
  const generation = requireGeneration('清除')
  if (generation === null) return
  resetMessages()
  clearDraft()
  setWorking(true)
  try {
    const status = await clearCredential(generation)
    notice.value = '已清除本机 Key。删除会保留新的随机代次记录（不含任何秘密），防止旧配置复用。'
    ownGeneration.value = status.credential_generation
    emit('change', status)
  } catch (cause) {
    if (isDefinitiveAiError(cause)) {
      errorText.value = aiErrorText(cause)
    } else {
      await refreshStatusAfterUnknown('清除')
    }
  } finally {
    setWorking(false)
  }
}
</script>

<template>
  <section class="credential-form" aria-labelledby="credential-title">
    <h4 id="credential-title">本机凭据</h4>
    <p v-if="!props.supported" class="muted">
      当前系统不支持本机安全存储，未写入任何内容；其余本地功能照常可用。
    </p>
    <template v-else>
      <p class="muted">
        Key 只保存在本机 Windows 凭据库，仅在线发送时使用，不会出现在核对内容或日志里。
        界面不显示 Key 的任何部分，也不代表在线调用已经连通。
      </p>
      <label class="key-row">
        <span>粘贴 API Key（点保存后立即从输入框清除）</span>
        <input
          v-model="keyInput" type="password" autocomplete="off" spellcheck="false"
          :disabled="blocked"
        />
      </label>
      <p v-if="errorText" class="error-line" role="alert">{{ errorText }}</p>
      <p v-if="notice" class="notice-line">{{ notice }}</p>
      <div class="actions">
        <button type="button" class="primary" :disabled="!hasInput || blocked" @click="submitKey">
          保存凭据
        </button>
        <button
          type="button" :disabled="blocked || props.generation === null" @click="removeKey"
        >
          清除本机凭据
        </button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.credential-form { border-top: 1px solid var(--line); margin-top: 12px; padding-top: 10px; }
.credential-form h4 { font-size: 13px; margin: 0 0 4px; }
.key-row { display: flex; flex-direction: column; font-size: 13px; gap: 4px; margin: 8px 0; }
.muted { color: var(--muted); margin: 4px 0; }
.error-line { color: var(--danger, #8a4b00); margin: 4px 0; }
.notice-line { color: var(--accent); margin: 4px 0; }
.actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 8px; }
</style>
