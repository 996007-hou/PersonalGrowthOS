<script setup lang="ts">
import type { OperationView } from '../operation'

const props = defineProps<{ view: OperationView; busy?: boolean }>()
const emit = defineEmits<{ action: [id: string] }>()
</script>

<template>
  <div v-if="props.view.phase !== 'idle'" class="operation-status" :class="props.view.phase" role="status"
    :aria-live="props.view.phase === 'running' ? 'polite' : 'assertive'">
    <p class="operation-title">{{ props.view.title }}<span v-if="props.view.code" class="operation-code">{{ props.view.code }}</span></p>
    <p class="operation-reason">{{ props.view.reason }}</p>
    <div class="operation-actions">
      <button v-for="action in props.view.actions" :key="action.id" type="button"
        :class="{ primary: action.id === 'recheck' || action.id === 'retry' }"
        :disabled="props.busy && action.id !== 'cancel-wait'"
        @click="emit('action', action.id)">{{ action.label }}</button>
    </div>
  </div>
</template>

<style scoped>
.operation-status { margin: 12px 0 0; padding: 12px 14px; border-radius: 8px; border: 1px solid var(--border, #d8d8d8); background: var(--surface, #fafafa); }
.operation-status.running { border-color: var(--accent, #3a6ea5); }
.operation-status.failed { border-color: var(--danger, #b3543f); }
.operation-status.unknown { border-color: var(--warn, #b08528); }
.operation-title { margin: 0 0 6px; font-weight: 600; }
.operation-code { margin-left: 8px; font-size: 12px; color: var(--muted, #666); font-weight: 400; }
.operation-reason { margin: 0; color: var(--muted, #555); max-width: 72ch; }
.operation-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
</style>
