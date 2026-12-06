<script setup lang="ts">
import { computed } from 'vue'
import type { AiJobStatus, AiPreparation } from '../ai-api'
import { MISSING_LABELS, PURPOSES, formatMicros } from '../ai-api'

// 可复用本机核对区（R1 §7）：只读展示与事件。
// 这始终是"本机核对草稿"，不是实际供应商请求、发送授权或已保存记录。
const props = defineProps<{
  preparation: AiPreparation | null
  job: AiJobStatus | null
  busy: boolean
  expired: boolean
}>()

// 发送前完整披露：供应商/模型、报价与预留、实际材料（原文/事实/记忆/诊断）以及可折叠的 body。
const frozen = computed(() => (props.preparation?.frozen_request ?? null) as Record<string, any> | null)
const quoteView = computed(() => (frozen.value?.quote ?? null) as Record<string, any> | null)
const providerView = computed(() => (frozen.value?.provider ?? null) as Record<string, any> | null)
const materialView = computed(() => (frozen.value?.material ?? null) as Record<string, any> | null)
const bodyText = computed(() =>
  frozen.value?.body ? JSON.stringify(frozen.value.body, null, 2) : '',
)

const emit = defineEmits<{
  send: []
  cancel: []
  refresh: []
  discard: []
}>()

const purposeLabel = computed(() => {
  const purpose = props.preparation?.material.purpose
  return PURPOSES.find((item) => item.value === purpose)?.label ?? purpose ?? ''
})

const missingText = computed(() => {
  const items = props.preparation?.missing ?? []
  return items.map((item) => MISSING_LABELS[item] ?? item).join('、')
})

const stateLabels: Record<string, string> = {
  prepared: '等待发送确认', sending: '正在处理', ready: '已有本机建议',
  failed: '发送失败', unknown: '结果不确定', cancelled: '已取消', stale: '已失效',
}

const chargeLabels: Record<string, string> = {
  reserved: '费用已预留', settled: '费用已按响应结算', unverified: '费用待核对',
}

const outcomeVisible = computed(() => props.job !== null && props.job.state !== 'prepared')

// 模式按 preparation.mode 实际说明：live 已接线，不能再说"未启用发送"。
const isLive = computed(() => props.preparation?.mode === 'live')
const modeText = computed(() => {
  if (isLive.value) return '在线服务（DeepSeek，需你明确同意这一次）'
  if (props.preparation?.mode === 'test_fixture') return '隔离测试构造（非真实效果）'
  return '本机草稿'
})
// 一旦存在本次请求（job），横幅就不能再断言"尚未发送"：请求可能已经派出、已出结果，
// 也可能在派出前失败。结果态只说中性事实，结论与费用交给下面的状态区。
const bannerText = computed(() => {
  if (props.job !== null) {
    return `本次请求材料 — ${purposeLabel.value}。处理结果与费用请看下方状态；不要另建或重复发送。`
  }
  return isLive.value
    ? `发送前核对 — ${purposeLabel.value}。请核对下面的完整内容；这份材料尚未发送，只有你明确同意这一次才发送。`
    : `本机核对草稿 — ${purposeLabel.value}。请核对下面的完整内容。这份草稿尚未发送。`
})
const blockedText = computed(() =>
  isLive.value
    ? `还不能发送：${missingText.value || '条件不足'}。补齐这些条件后，仍需你明确同意这一次才发送。`
    : `还不能发送：${missingText.value || '条件不足'}。选择服务与报价前，这里只做本机核对。`,
)

const canSend = computed(() =>
  props.preparation !== null && props.preparation.sendable
  && props.job === null && !props.expired && !props.busy,
)
const canCancel = computed(() =>
  props.job !== null && (props.job.state === 'prepared' || props.job.state === 'sending')
  && !props.busy,
)
</script>

<template>
  <section v-if="preparation" class="material-review" aria-live="polite">
    <p class="review-banner">{{ bannerText }}</p>
    <dl class="review-facts">
      <div><dt>模式</dt><dd>{{ modeText }}</dd></div>
      <div><dt>有效期</dt><dd>{{ expired ? '已过期，请重新准备' : '10 分钟内有效' }}</dd></div>
    </dl>
    <details class="review-details">
      <summary>技术核对信息</summary>
      <dl class="review-facts">
        <div><dt>资料版本</dt><dd>{{ preparation.revision }}</dd></div>
        <div><dt>内容校验值</dt><dd class="digest">{{ preparation.material_digest }}</dd></div>
      </dl>
    </details>
    <h4>本次核对的正文</h4>
    <p class="input-echo">{{ preparation.material.input_text }}</p>
    <h4>主动选定的目标摘要</h4>
    <p v-if="preparation.material.goals.length === 0" class="muted">未选择任何目标（默认零选）。</p>
    <ul v-else class="goal-list">
      <li v-for="goal in preparation.material.goals" :key="goal.id">
        <span>{{ goal.title }}</span>
        <span class="muted">期限 {{ goal.deadline }} · 标准：{{ goal.success_criteria }}</span>
      </li>
    </ul>
    <p v-if="!preparation.sendable" class="blocked-note">{{ blockedText }}</p>
    <p v-if="preparation.frozen_request === null" class="muted">
      这份草稿仅在本机核对，尚未授权发送。
    </p>
    <details v-if="frozen" class="disclosure">
      <summary>核对实际发送内容与报价</summary>
      <dl>
        <div><dt>服务 / 模型</dt><dd>{{ providerView?.provider ?? '—' }} / {{ providerView?.model ?? '—' }}</dd></div>
        <div><dt>端点</dt><dd class="mono">{{ providerView?.endpoint ?? '—' }}</dd></div>
        <div><dt>提示模板版本</dt><dd>{{ providerView?.prompt_version ?? '—' }}</dd></div>
        <div><dt>报价版本 / 币种</dt><dd>{{ quoteView?.version ?? '—' }} / {{ quoteView?.currency ?? '—' }}</dd></div>
        <div><dt>输入上界 / 输出上界</dt><dd>{{ quoteView?.input_tokens_bound ?? '—' }} / {{ quoteView?.output_tokens_bound ?? '—' }} tokens</dd></div>
        <div><dt>本次最大预留</dt><dd>{{ quoteView ? formatMicros(quoteView.reserve_micros) : '—' }}（上限 {{ quoteView ? formatMicros(quoteView.reserve_micros) : '—' }}）</dd></div>
        <div><dt>费率（输入 / 输出）</dt><dd>{{ quoteView?.input_rate_micros_per_million ?? '—' }} / {{ quoteView?.output_rate_micros_per_million ?? '—' }} 微元每百万 token</dd></div>
      </dl>
      <template v-if="materialView">
        <h4>实际材料</h4>
        <p v-if="materialView.record" class="muted small">原文（逐字）：</p>
        <blockquote v-if="materialView.record" class="quote">{{ materialView.record.raw_text }}</blockquote>
        <p v-if="materialView.record?.confirmed_fact" class="muted small">
          已确认事实：{{ materialView.record.confirmed_fact.statement }}
        </p>
        <p v-if="materialView.purpose === 'record_facts' && !materialView.record" class="muted small">
          尚未选择原文记录。
        </p>
        <div v-if="materialView.recovery_scope" class="muted small">
          恢复范围：{{ materialView.recovery_scope.diagnose_from }} 至
          {{ materialView.recovery_scope.diagnose_until }}（未来 {{ materialView.recovery_scope.from_date }}
          至 {{ materialView.recovery_scope.until_date }}）
        </div>
        <p v-if="materialView.diagnosis" class="muted small">已生成本机诊断并随材料发送。</p>
        <div v-if="materialView.context?.items?.length" class="muted small">
          选中记忆：{{ materialView.context.items.length }} 条
          <ul>
            <li v-for="(item, index) in materialView.context.items" :key="index">
              v{{ item.version }} · {{ item.content }}
            </li>
          </ul>
        </div>
      </template>
      <details v-if="bodyText" class="body">
        <summary>展开实际 POST body</summary>
        <pre class="mono">{{ bodyText }}</pre>
      </details>
    </details>
    <section v-if="outcomeVisible && job" class="outcome">
      <h4>这次请求的状态</h4>
      <p>{{ stateLabels[job.state] ?? job.state }}{{ job.message ? ` — ${job.message}` : '' }}</p>
      <p v-if="job.result" class="outcome-result">{{ job.result.summary }}</p>
      <p v-if="job.charge_state" class="muted">{{ chargeLabels[job.charge_state] ?? job.charge_state }}
        <template v-if="job.state === 'stale' || job.state === 'failed' || job.state === 'unknown'">
          ；费用不会因此返还。
        </template>
      </p>
    </section>
    <div class="review-actions">
      <button
        type="button" class="primary" :disabled="!canSend" :aria-busy="busy"
        @click="emit('send')"
      >
        同意并发送这一次
      </button>
      <button type="button" :disabled="!canCancel" @click="emit('cancel')">停止等待/取消</button>
      <button type="button" :disabled="busy || job === null" @click="emit('refresh')">
        查询这次请求
      </button>
      <button
        type="button" :disabled="busy || (job !== null && job.state === 'unknown')"
        @click="emit('discard')"
      >
        放弃草稿
      </button>
    </div>
    <p v-if="expired" class="blocked-note">核对草稿已过期：输入与目标选择已保留，请重新准备。</p>
  </section>
</template>

<style scoped>
.material-review { border-top: 1px solid var(--line); margin-top: 14px; padding-top: 12px; }
.review-banner { font-weight: 600; margin: 0 0 10px; }
.review-facts { display: grid; gap: 4px 18px; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); margin: 0 0 10px; }
.review-facts div { display: flex; gap: 8px; }
.review-facts dt { color: var(--muted); }
.review-facts dd { margin: 0; min-width: 0; }
.review-details { color: var(--muted); margin: 10px 0; }
.review-details summary { cursor: pointer; }
.digest { overflow-wrap: anywhere; }
h4 { font-size: 13px; margin: 12px 0 4px; }
.input-echo { border: 1px solid var(--line); margin: 0; padding: 10px; white-space: pre-wrap; overflow-wrap: anywhere; }
.goal-list { list-style: none; margin: 0; padding: 0; }
.goal-list li { border-bottom: 1px solid var(--line); display: flex; gap: 12px; justify-content: space-between; padding: 8px 0; }
.muted { color: var(--muted); }
.blocked-note { color: var(--danger, #8a4b00); margin: 10px 0 0; }
.outcome { border-top: 1px solid var(--line); margin-top: 12px; padding-top: 8px; }
.outcome-result { border: 1px solid var(--line); padding: 10px; white-space: pre-wrap; }
.review-actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px; }
/* 展开的 POST body 可能是一整行长 JSON：保持逐字完整的同时让它在本组件内换行，
   而不是把 pre 撑到超出软件页面宽度（H04）。仅作用于此组件，不影响其它 pre。 */
.body pre { white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
