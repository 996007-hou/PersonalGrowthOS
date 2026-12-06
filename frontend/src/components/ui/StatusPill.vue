<script lang="ts">
/** 操作状态基元：五种可分辨状态 + 中性。父级传入状态键，标签与色调统一由本组件给出。 */
export type PgoStatus = 'clean' | 'busy' | 'unsaved' | 'saved-draft' | 'failed' | 'unknown' | 'info' | 'success'
export const PGO_STATUS_LABELS: Record<PgoStatus, string> = {
  'clean': '无未保存内容',
  'busy': '处理中',
  'unsaved': '草稿未保存',
  'saved-draft': '已保存草稿',
  'failed': '保存失败',
  'unknown': '结果未知',
  'info': '提示',
  'success': '已完成',
}
export const PGO_STATUS_TONES: Record<PgoStatus, string> = {
  'clean': 'neutral', 'busy': 'busy', 'unsaved': 'warning', 'saved-draft': 'saved',
  'failed': 'danger', 'unknown': 'unknown', 'info': 'info', 'success': 'success',
}
</script>

<script setup lang="ts">
import { computed } from 'vue'
const props = withDefaults(defineProps<{
  /** 状态键；未知字符串按 info 展示并原样作标签 */
  status: string
  /** 覆盖默认标签 */
  label?: string
  /** 处理中时是否带动点（prefers-reduced-motion 下自动停用） */
  spin?: boolean
}>(), { spin: true })
const known = computed(() => (props.status in PGO_STATUS_LABELS) ? props.status as PgoStatus : null)
const tone = computed(() => known.value ? PGO_STATUS_TONES[known.value] : 'info')
const text = computed(() => props.label ?? (known.value ? PGO_STATUS_LABELS[known.value] : props.status))
</script>

<template>
  <span class="pgo-pill" :class="[`pgo-pill--${tone}`, { 'pgo-pill--spin': spin && status === 'busy' }]" role="status">
    <span v-if="status === 'busy'" class="pgo-pill__dot" aria-hidden="true"></span>
    <span class="pgo-pill__text">{{ text }}</span>
  </span>
</template>

<style scoped>
.pgo-pill {
  display: inline-flex; align-items: center; gap: 6px; flex: none; white-space: nowrap;
  min-height: 22px; padding: 1px 10px; border-radius: 999px; border: 1px solid transparent;
  font-size: 12px; font-weight: 550; line-height: 1.5; letter-spacing: .01em;
}
.pgo-pill__text { overflow-wrap: anywhere; }
.pgo-pill__dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex: none; }
.pgo-pill--spin .pgo-pill__dot { animation: pgo-pill-busy 1.1s ease-in-out infinite; }
@keyframes pgo-pill-busy { 0%, 100% { opacity: 1; } 50% { opacity: .35; } }
@media (prefers-reduced-motion: reduce) { .pgo-pill--spin .pgo-pill__dot { animation: none; } }

/* 淡底 + 同色深字；负色只用于小图标/胶囊，不铺成背景 */
.pgo-pill--neutral { background: var(--pgo-status-neutral-bg, #eef1f6); border-color: var(--pgo-status-neutral-line, #d3d8e2); color: var(--pgo-status-neutral-ink, #4b5768); }
.pgo-pill--info { background: var(--accent-soft, #eef4ff); border-color: var(--accent-line, #c7dbfb); color: var(--pgo-status-info-ink, #204c9e); }
.pgo-pill--busy { background: var(--pgo-status-busy-bg, #eef1f6); border-color: var(--pgo-status-busy-line, #c3cbda); color: var(--pgo-status-busy-ink, #3a4a63); }
.pgo-pill--saved { background: var(--positive-soft, #ecf8f2); border-color: var(--pgo-status-saved-line, #bfe0d0); color: var(--positive, #157a52); }
.pgo-pill--success { background: var(--positive-soft, #ecf8f2); border-color: var(--pgo-status-saved-line, #bfe0d0); color: var(--positive, #157a52); }
.pgo-pill--warning { background: var(--pgo-status-warning-bg, #fdf6e7); border-color: var(--pgo-status-warning-line, #ecd9a8); color: var(--warning, #8a5a12); }
.pgo-pill--danger { background: var(--danger-soft, #fdf0ef); border-color: var(--pgo-status-danger-line, #eec6c3); color: var(--danger, #b3261e); }
.pgo-pill--unknown { background: var(--pgo-status-unknown-bg, #f4f0fa); border-color: var(--pgo-status-unknown-line, #d8ccec); color: var(--pgo-status-unknown-ink, #5b4a86); }
</style>
