<script setup lang="ts">
import { nextTick, ref } from 'vue'
defineProps<{ disabled: boolean }>()
const emit = defineEmits<{ create: [message: string] }>()
/* 父级持有草稿：展开状态只影响外观，收起不清空输入。 */
const message = defineModel<string>({ required: true })
const open = ref(false)
const input = ref<HTMLTextAreaElement | null>(null)
function submit() { if (message.value.trim()) emit('create', message.value) }
function toggle() { open.value = !open.value }
/* 页头「新建目标」入口：展开并聚焦本输入区，不产生任何请求。 */
function expand() {
  open.value = true
  void nextTick(() => { input.value?.scrollIntoView({ block: 'center' }); input.value?.focus({ preventScroll: true }) })
}
defineExpose({ expand })
</script>
<template>
  <section class="quick-goal" :class="{ 'is-open': open }" aria-label="直接建立目标">
    <h2 class="quick-goal-heading">{{ open ? '你想完成什么？' : '今天想推进什么？' }}</h2>
    <p class="quick-goal-hint muted small">
      {{ open ? '写下想做的事，自动填入目标名称和完成标准；内容可以修改，确认后才保存。' : '一句话描述，生成可修改的目标草稿。' }}
    </p>
    <form @submit.prevent="submit">
      <label class="visually-hidden" for="quick-goal-message">用自己的话描述想完成的事</label>
      <textarea id="quick-goal-message" ref="input" class="quick-goal-input" :class="{ 'is-collapsed': !open }" v-model="message" rows="2" maxlength="8000" :disabled="disabled"
        placeholder="例如：我想在接下来的一个月学习英语，每天两个小时。" @focus="open = true" />
      <div class="quick-goal-actions">
        <button v-if="!open" type="button" class="text-button quick-goal-toggle" :disabled="disabled" :aria-expanded="open" @click="toggle">展开输入</button>
        <button v-else type="button" class="text-button quick-goal-toggle" :disabled="disabled || !message.trim()" :aria-expanded="open" @click="toggle">收起</button>
        <button class="primary" type="submit" :disabled="disabled || !message.trim()">生成目标</button>
      </div>
    </form>
  </section>
</template>
<style scoped>
.quick-goal { margin-bottom: 20px; padding: 16px 20px; background: var(--surface); border: 1px solid var(--line); border-radius: 12px; }
.quick-goal-heading { margin: 0; font-size: 15px; font-weight: 650; }
.quick-goal-hint { margin: 5px 0 0; }
.quick-goal form { margin: 12px 0 0; display: flex; flex-direction: column; gap: 10px; }
.quick-goal-input { min-height: 44px; resize: vertical; line-height: 1.6; }
.quick-goal-input.is-collapsed { min-height: 44px; height: 44px; resize: none; overflow: hidden; }
.quick-goal-actions { display: flex; align-items: center; justify-content: flex-end; gap: 10px; }
.quick-goal-toggle { order: -1; margin-right: auto; }
.visually-hidden { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
@media (max-width: 640px) {
  .quick-goal { padding: 14px 16px; }
  .quick-goal-actions { flex-wrap: wrap; }
  .quick-goal-actions .primary { flex: 1 1 auto; }
}
</style>
