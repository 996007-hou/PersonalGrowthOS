<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import type { GoalSummary } from '../api'

const props = defineProps<{
  target: { goal: GoalSummary; action: 'delete' | 'restore'; taskCount?: number; plannedMinutes?: number; plannedDays?: number } | null
  busy: boolean; error: string; stale: boolean
}>()
const emit = defineEmits<{ confirm: []; cancel: []; reload: [] }>()
const dialog = ref<HTMLDialogElement>(), cancelButton = ref<HTMLButtonElement>()
watch(() => props.target, async target => {
  await nextTick()
  if (target) { dialog.value?.showModal(); cancelButton.value?.focus() }
  else dialog.value?.close()
}, { flush: 'post' })
</script>

<template>
  <dialog ref="dialog" class="goal-lifecycle-dialog" aria-labelledby="goal-lifecycle-title" aria-describedby="goal-lifecycle-description" @cancel.prevent="!busy && emit('cancel')">
    <template v-if="target">
      <h2 id="goal-lifecycle-title">{{ target.action === 'delete' ? '删除这个目标？' : '恢复这个目标？' }}</h2>
      <p class="removal-goal-title">{{ target.goal.title }}</p>
      <p v-if="target.action === 'delete'" id="goal-lifecycle-description">该目标的 {{ target.taskCount }} 个任务将从今日安排和时间安排中移除。任务状态与历史计划保留，可在“已删除”中恢复。</p>
      <p v-else id="goal-lifecycle-description">恢复原任务、完成状态和安排日期。如果时间已被其他安排占用，请在恢复后到时间安排重新核对。</p>
      <p v-if="target.action === 'delete'" class="muted small">原计划涉及 {{ target.plannedDays }} 天、{{ target.plannedMinutes }} 分钟。其他目标、课表与总时间预算保持。</p>
      <p v-if="error" class="feedback error" role="alert">{{ error }}</p>
      <div class="removal-actions">
        <button ref="cancelButton" :disabled="busy" @click="emit('cancel')">{{ target.action === 'delete' ? '保留目标' : '暂不恢复' }}</button>
        <button v-if="stale" class="primary" :disabled="busy" @click="emit('reload')">重新读取目标</button>
        <button v-else :class="target.action === 'delete' ? 'danger-button' : 'primary'" :disabled="busy" @click="emit('confirm')">{{ busy ? '正在保存…' : target.action === 'delete' ? '确认删除' : '确认恢复' }}</button>
      </div>
    </template>
  </dialog>
</template>
