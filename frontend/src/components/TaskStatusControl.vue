<script setup lang="ts">
import { ref, watch } from 'vue'
const props = defineProps<{ taskId: string; title: string; status: string; goalStatus: string; disabled: boolean }>()
const emit = defineEmits<{ change: [taskId: string, status: 'done' | 'todo'] }>()
const confirming = ref(false)
watch(() => props.status, () => { confirming.value = false })
</script>

<template>
  <div class="task-status-control">
    <span class="task-state" :class="{ completed: status==='done' }">{{ status==='done' ? '已完成' : status==='in_progress' ? '进行中' : status==='dropped' ? '已移除' : '待完成' }}</span>
    <button v-if="!confirming && goalStatus==='active' && status!=='dropped'" :disabled="disabled" @click="confirming=true">{{ status==='done' ? '取消完成' : '标记完成' }}</button>
    <div v-if="confirming" class="status-confirmation" role="group" :aria-label="title+'的完成确认'">
      <p>{{ status==='done' ? '将整项任务恢复为待完成？' : '确认整项任务已完成？这项任务在其他日期的安排也会显示完成。' }}</p>
      <div class="secondary-actions"><button class="primary" :disabled="disabled" @click="emit('change',taskId,status==='done' ? 'todo' : 'done')">{{ status==='done' ? '确认取消完成' : '确认任务完成' }}</button><button :disabled="disabled" @click="confirming=false">暂不修改</button></div>
    </div>
  </div>
</template>
