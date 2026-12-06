<script setup lang="ts">
import { computed, useSlots } from 'vue'
import StatusPill from './StatusPill.vue'

/**
 * ActionBar：页面级动作条。一个页面一个主要动作（primary 插槽放填充按钮），
 * 次要动作集中在 secondary，状态/上下文放 start。只承载布局与展示，动作回调由父级按钮自带。
 */
const props = withDefaults(defineProps<{
  /** 业务忙时为 true：仅提示，不禁用插槽内按钮（由父级决定） */
  busy?: boolean
  /** 操作状态键（clean 时不显示）：与 StatusPill 同语义 */
  status?: string
  /** 动作条文案的无障碍名称 */
  label?: string
}>(), { busy: false, status: 'clean', label: '页面动作' })

const slots = useSlots()
const hasStart = computed(() => !!slots.start)
const hasSecondary = computed(() => !!slots.secondary)
const hasPrimary = computed(() => !!slots.primary)
const showStatus = computed(() => props.status !== 'clean' || props.busy)
const statusKey = computed(() => props.busy ? 'busy' : props.status)
</script>

<template>
  <div class="pgo-actionbar" role="group" :aria-label="label">
    <div v-if="hasStart || showStatus" class="pgo-actionbar__start">
      <StatusPill v-if="showStatus" :status="statusKey" class="pgo-actionbar__status" />
      <div v-if="hasStart" class="pgo-actionbar__context"><slot name="start" /></div>
    </div>
    <div class="pgo-actionbar__end">
      <div v-if="hasSecondary" class="pgo-actionbar__secondary"><slot name="secondary" /></div>
      <div v-if="hasPrimary" class="pgo-actionbar__primary"><slot name="primary" /></div>
    </div>
  </div>
</template>

<style scoped>
.pgo-actionbar {
  display: flex; align-items: center; justify-content: space-between; gap: 16px;
  margin-top: 20px; padding-top: 16px; border-top: 1px solid var(--line, #e5e8ee);
  font-size: var(--text-md, 13.5px); flex-wrap: wrap;
}
.pgo-actionbar__start { display: flex; align-items: center; gap: 12px; min-width: 0; flex: 1 1 200px; }
.pgo-actionbar__context { color: var(--muted, #6b7280); min-width: 0; overflow-wrap: anywhere; }
.pgo-actionbar__end { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; justify-content: flex-end; }
.pgo-actionbar__secondary { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pgo-actionbar__primary { display: flex; align-items: center; gap: 8px; }
.pgo-actionbar__secondary :deep(button), .pgo-actionbar__primary :deep(button) { min-height: 40px; padding: 9px 15px; margin: 0; }
.pgo-actionbar__start :deep(p) { margin: 0; }

@media (max-width: 720px) {
  .pgo-actionbar { flex-direction: column; align-items: stretch; gap: 12px; }
  .pgo-actionbar__start { flex: 0 1 auto; }
  .pgo-actionbar__end { justify-content: flex-start; }
}
</style>
