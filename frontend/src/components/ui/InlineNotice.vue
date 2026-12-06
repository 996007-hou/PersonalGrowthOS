<script lang="ts">
/** 五种操作状态 + 中性/信息/成功的行内提示；只承载展示、插槽与明确动作位置。 */
export type InlineNoticeStatus = 'clean' | 'busy' | 'unsaved' | 'saved-draft' | 'failed' | 'unknown' | 'info' | 'success' | 'neutral'
export const INLINE_NOTICE_TONE: Record<InlineNoticeStatus, string> = {
  'clean': 'neutral', 'busy': 'busy', 'unsaved': 'warning', 'saved-draft': 'saved',
  'failed': 'danger', 'unknown': 'unknown', 'info': 'info', 'success': 'success', 'neutral': 'neutral',
}
</script>

<script setup lang="ts">
import { computed, useSlots } from 'vue'
import StatusPill from './StatusPill.vue'

const props = withDefaults(defineProps<{
  /** 操作状态键，决定色调与状态标签；与 StatusPill 同一套语义 */
  status: InlineNoticeStatus
  /** 覆盖状态标签（状态语义不变） */
  label?: string
  /** 标题行（可选）：一句话说明发生了什么 */
  title?: string
  /** 补充说明（可选）：比正文更细的依据、时间或版本信息 */
  detail?: string
  /** 紧凑模式：单行提示，状态胶囊与正文同一行 */
  compact?: boolean
}>(), { compact: false })

const slots = useSlots()
const tone = computed(() => INLINE_NOTICE_TONE[props.status] ?? 'neutral')
const hasActions = computed(() => !!slots.actions)
const hasDetail = computed(() => !!props.detail || !!slots.detail)
</script>

<template>
  <div class="pgo-notice" :class="[`pgo-notice--${tone}`, { 'pgo-notice--compact': compact }]" role="status">
    <div class="pgo-notice__head">
      <StatusPill :status="status" :label="label" class="pgo-notice__pill" />
      <div class="pgo-notice__body">
        <p v-if="title" class="pgo-notice__title">{{ title }}</p>
        <div class="pgo-notice__text"><slot /></div>
        <div v-if="hasDetail" class="pgo-notice__detail">{{ detail }}<slot name="detail" /></div>
      </div>
    </div>
    <!-- 动作位置固定在提示内右侧（窄窗落到下方）：失败可放重试，未知可放核对，草稿可放继续编辑/放弃 -->
    <div v-if="hasActions" class="pgo-notice__actions"><slot name="actions" /></div>
  </div>
</template>

<style scoped>
.pgo-notice {
  display: flex; align-items: flex-start; justify-content: space-between; gap: 14px;
  padding: 12px 16px; margin: 0 0 16px;
  border: 1px solid var(--pgo-notice-line, var(--line)); border-radius: var(--radius-md, 8px);
  background: var(--pgo-notice-bg, var(--surface));
  font-size: var(--text-md, 13.5px); line-height: 1.55; overflow-wrap: anywhere;
}
.pgo-notice__head { display: flex; align-items: flex-start; gap: 10px; min-width: 0; flex: 1 1 auto; }
.pgo-notice__pill { margin-top: 1px; }
.pgo-notice__body { min-width: 0; }
.pgo-notice__title { margin: 0 0 2px; font-weight: 600; color: var(--ink-strong, #111827); }
.pgo-notice__text { margin: 0; color: var(--ink, #1f2937); }
.pgo-notice__detail { margin-top: 6px; color: var(--muted, #6b7280); font-size: var(--text-sm, 12.5px); }
.pgo-notice__actions {
  display: flex; align-items: center; gap: 8px; flex: none; flex-wrap: wrap;
  justify-content: flex-end; align-self: center;
}
.pgo-notice__actions :deep(button) { min-height: 36px; padding: 7px 13px; font-size: 13px; margin: 0; }

.pgo-notice--compact { align-items: center; padding: 8px 14px; margin-bottom: 12px; }
.pgo-notice--compact .pgo-notice__head { align-items: center; }

/* 淡底 + 同色深字；红/警示只做信号，不铺成大面积背景 */
.pgo-notice--neutral { --pgo-notice-bg: var(--surface); --pgo-notice-line: var(--line); }
.pgo-notice--info { --pgo-notice-bg: var(--accent-soft, #eef4ff); --pgo-notice-line: var(--accent-line, #c7dbfb); }
.pgo-notice--info .pgo-notice__text { color: var(--pgo-status-info-ink, #204c9e); }
.pgo-notice--busy { --pgo-notice-bg: var(--pgo-status-busy-bg, #eef1f6); --pgo-notice-line: var(--pgo-status-busy-line, #c3cbda); }
.pgo-notice--busy .pgo-notice__text { color: var(--pgo-status-busy-ink, #3a4a63); }
.pgo-notice--saved, .pgo-notice--success { --pgo-notice-bg: var(--positive-soft, #ecf8f2); --pgo-notice-line: var(--pgo-status-saved-line, #bfe0d0); }
.pgo-notice--saved .pgo-notice__text, .pgo-notice--success .pgo-notice__text { color: var(--positive, #157a52); }
.pgo-notice--warning { --pgo-notice-bg: var(--pgo-status-warning-bg, #fdf6e7); --pgo-notice-line: var(--pgo-status-warning-line, #ecd9a8); }
.pgo-notice--warning .pgo-notice__text { color: var(--warning, #8a5a12); }
.pgo-notice--danger { --pgo-notice-bg: var(--danger-soft, #fdf0ef); --pgo-notice-line: var(--pgo-status-danger-line, #eec6c3); }
.pgo-notice--danger .pgo-notice__text { color: var(--danger, #b3261e); }
.pgo-notice--unknown { --pgo-notice-bg: var(--pgo-status-unknown-bg, #f4f0fa); --pgo-notice-line: var(--pgo-status-unknown-line, #d8ccec); }
.pgo-notice--unknown .pgo-notice__text { color: var(--pgo-status-unknown-ink, #5b4a86); }

@media (max-width: 720px) {
  .pgo-notice { flex-direction: column; align-items: stretch; }
  .pgo-notice__actions { justify-content: flex-start; align-self: stretch; }
}
</style>
