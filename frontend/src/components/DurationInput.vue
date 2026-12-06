<script setup lang="ts">
import { ref, watch } from 'vue'
import { checkMinutes, displayToMinutes, formatDuration, minutesToDisplay, planInput, type DurationUnit } from '../time-units'

/* 共用时长输入（共同接口 B 提供）：
   modelValue 始终是规范化分钟（number|null，null=尚未填写）；
   小时/分钟只是展示方式，切换单位不改变实际分钟；2小时=120、1.5小时=90。
   allowZero=true 时明确的 0 表示“不安排”；任务估时用 allowZero=false（正数）。
   validity 只反映“已填写的值是否合法”，未填写（null）不算非法。 */
const props = withDefaults(defineProps<{
  modelValue: number | null
  allowZero?: boolean
  maxMinutes?: number
  disabled?: boolean
  id?: string
  ariaLabel?: string
}>(), { allowZero: false, maxMinutes: 1440, disabled: false, ariaLabel: '时长' })
const emit = defineEmits<{
  'update:modelValue': [value: number | null]
  validity: [valid: boolean]
}>()
const unit = ref<DurationUnit>('minutes')
const text = ref('')
const error = ref('')
/* 编辑中不从 model 回写文本：逐字输入小数（如 1.5）不被改写或清空。 */
const editing = ref(false)

function syncFromModel() {
  if (editing.value) return
  text.value = props.modelValue === null ? '' : minutesToDisplay(props.modelValue, unit.value)
  const check = checkMinutes(props.modelValue, { allowZero: props.allowZero, maxMinutes: props.maxMinutes })
  error.value = check.message
  emit('validity', check.ok)
}
syncFromModel()
watch(() => [props.modelValue, props.allowZero, props.maxMinutes], syncFromModel)

function onInput(event: Event) {
  editing.value = true
  text.value = (event.target as HTMLInputElement).value
  // planInput：无效文本（含无法换算为整数分钟）只提示并保留原编辑文字与旧值，不静默改值
  const plan = planInput(text.value, unit.value, { allowZero: props.allowZero, maxMinutes: props.maxMinutes })
  error.value = plan.message
  if (plan.action === 'set') emit('update:modelValue', plan.minutes)
  emit('validity', plan.valid)
}

function onFocus() { editing.value = true }

function onBlur() {
  editing.value = false
  // 结束编辑时归一化展示；非法原文保留显示，不清掉用户输入
  const raw = text.value.trim()
  if (raw === '' || displayToMinutes(raw, unit.value) !== null) syncFromModel()
}

function switchUnit(next: DurationUnit) {
  if (next === unit.value) return
  unit.value = next
  // 只换算展示，实际分钟（modelValue）不变
  editing.value = false
  syncFromModel()
}

const summary = () => {
  if (props.modelValue === null) return '待设置'
  if (props.modelValue === 0 && props.allowZero) return '0 分钟 · 不安排'
  return formatDuration(props.modelValue)
}
</script>

<template>
  <span class="duration-input" :class="{ 'is-invalid': !!error }">
    <input
      :id="id" class="duration-value" type="text" inputmode="decimal" :value="text"
      :disabled="disabled" :aria-label="ariaLabel" :aria-invalid="!!error"
      @input="onInput" @focus="onFocus" @blur="onBlur"
    >
    <span class="duration-unit" role="group" aria-label="时长单位">
      <button type="button" :class="{ active: unit === 'minutes' }" :aria-pressed="unit === 'minutes'" :disabled="disabled" @click="switchUnit('minutes')">分钟</button>
      <button type="button" :class="{ active: unit === 'hours' }" :aria-pressed="unit === 'hours'" :disabled="disabled" @click="switchUnit('hours')">小时</button>
    </span>
    <span class="duration-summary" aria-live="polite">{{ summary() }}</span>
    <span v-if="error" class="duration-error" role="alert">{{ error }}</span>
  </span>
</template>

<style scoped>
.duration-input { display: inline-grid; grid-template-columns: minmax(64px, 96px) auto; grid-template-areas: 'value unit' 'summary summary' 'error error'; gap: 4px 8px; align-items: center; min-width: 0; }
.duration-value { grid-area: value; width: 100%; min-height: 38px; padding: 7px 10px; border: 1px solid var(--line); border-radius: 8px; font: inherit; font-variant-numeric: tabular-nums; background: #fff; color: var(--ink); }
.duration-unit { grid-area: unit; display: inline-flex; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
.duration-unit button { min-height: 38px; padding: 0 10px; border: 0; background: #fff; color: var(--muted); font-size: 12px; cursor: pointer; }
.duration-unit button + button { border-left: 1px solid var(--line); }
.duration-unit button.active { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.duration-summary { grid-area: summary; color: var(--muted); font-size: 11.5px; white-space: nowrap; }
.duration-error { grid-area: error; color: var(--danger); font-size: 11.5px; }
.duration-input.is-invalid .duration-value { border-color: var(--danger); }
@media (max-width: 720px) {
  .duration-input { grid-template-columns: minmax(0, 1fr) auto; width: 100%; }
}
</style>
