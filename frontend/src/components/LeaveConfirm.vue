<script setup lang="ts">
import type { LeavePlan } from '../leave'

const props = defineProps<{ plan: LeavePlan; targetLabel: string; error?: string }>()
const emit = defineEmits<{ choose: [id: string]; close: [] }>()
</script>

<template>
  <div class="leave-backdrop" @keydown.esc="emit('close')" @click.self="emit('close')">
    <section class="leave-dialog" role="dialog" aria-modal="true" aria-label="切换前确认">
      <h2>切换到「{{ props.targetLabel }}」前，还有未完成的内容</h2>
      <ul class="leave-reasons">
        <li v-for="blocker in props.plan.blockers" :key="blocker.title">
          <strong>{{ blocker.title }}</strong>
          <span>{{ blocker.reason }}</span>
        </li>
      </ul>
      <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
      <div class="leave-actions">
        <button v-for="choice in props.plan.choices" :key="choice.id" type="button"
          :class="{ primary: choice.kind === 'primary', destructive: choice.kind === 'destructive' }"
          @click="emit('choose', choice.id)">{{ choice.label }}</button>
      </div>
      <p class="leave-note">取消或按 Esc 关闭本窗口不会退出应用，也不会丢掉已经保存的草稿。</p>
    </section>
  </div>
</template>

<style scoped>
.leave-backdrop { position: fixed; inset: 0; background: rgba(20, 24, 30, 0.35); display: flex; align-items: center; justify-content: center; z-index: 40; }
.leave-dialog { background: var(--surface, #fff); color: var(--text, #1d2430); border-radius: 10px; padding: 20px 22px; width: min(560px, calc(100vw - 32px)); box-shadow: 0 12px 32px rgba(0, 0, 0, 0.18); }
.leave-dialog h2 { margin: 0 0 12px; font-size: 18px; }
.leave-reasons { margin: 0 0 16px; padding-left: 18px; }
.leave-reasons li { margin-bottom: 8px; }
.leave-reasons strong { display: block; }
.leave-reasons span { color: var(--muted, #555); }
.leave-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.leave-note { margin: 14px 0 0; font-size: 12px; color: var(--muted, #666); }
.destructive { color: var(--danger, #b3543f); border-color: var(--danger, #b3543f); }
</style>
