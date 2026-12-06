<script setup lang="ts">
import { computed } from 'vue'
import type { AiPurpose } from '../ai-api'

// 三类在线候选的本地预览（R1 §5）：只显示、只能"采用成可编辑草案"，
// 绝不直接写业务数据。采用后由父组件填进对应的既有表单（目标草稿 / 事实核对 / 恢复诊断）。
type Candidate = Record<string, unknown> & { kind?: string; summary?: string }

const props = defineProps<{ purpose: AiPurpose; candidate: Candidate | null; canAdopt?: boolean }>()
const emit = defineEmits<{ adopt: [Candidate] }>()

const tasks = computed(() => (Array.isArray(props.candidate?.tasks) ? props.candidate!.tasks as Record<string, unknown>[] : []))
const facts = computed(() => (Array.isArray(props.candidate?.facts) ? props.candidate!.facts as Record<string, unknown>[] : []))
const explanations = computed(() => (Array.isArray(props.candidate?.explanations) ? props.candidate!.explanations as string[] : []))
const inferences = computed(() => (Array.isArray(props.candidate?.inferences) ? props.candidate!.inferences as string[] : []))
const unknowns = computed(() => (Array.isArray(props.candidate?.unknowns) ? props.candidate!.unknowns as string[] : []))
const caveats = computed(() => (Array.isArray(props.candidate?.caveats) ? props.candidate!.caveats as string[] : []))
const strategy = computed(() => (props.candidate?.preferred_strategy === 'spread' ? '分散安排' : '尽早安排'))

const kindOk = computed(() => props.candidate?.kind === props.purpose)

function text(value: unknown, fallback = '—'): string {
  return typeof value === 'string' && value.trim() ? value : fallback
}
</script>

<template>
  <section class="suggestion" aria-labelledby="ai-suggestion-title">
    <h4 id="ai-suggestion-title">在线候选（未采用前不改动任何记录）</h4>
    <p v-if="!kindOk" class="muted">候选内容与本次用途不一致，已拒绝采用。</p>
    <template v-else>
      <p class="muted">{{ text(props.candidate?.summary, '（未提供摘要）') }}</p>

      <template v-if="props.purpose === 'goal_plan'">
        <p><strong>{{ text(props.candidate?.title) }}</strong> · {{ text(props.candidate?.success_criteria) }}</p>
        <ul class="items">
          <li v-for="(task, index) in tasks" :key="index">
            {{ text(task.title) }} · {{ String(task.estimated_minutes ?? '?') }} 分钟 ·
            {{ task.cadence === 'daily' ? '每日' : '一次' }} · 优先级 {{ String(task.priority ?? '?') }}
          </li>
        </ul>
      </template>

      <template v-else-if="props.purpose === 'record_facts'">
        <ul class="items">
          <li v-for="(fact, index) in facts" :key="index">
            {{ text(fact.statement) }}
            <span class="muted">
              {{ text(fact.occurred_on, '日期未给') }} · {{ fact.duration_minutes === null || fact.duration_minutes === undefined ? '时长未给' : String(fact.duration_minutes) + ' 分钟' }}
            </span>
          </li>
        </ul>
        <p v-if="inferences.length" class="muted">推测（不会存为事实）：{{ inferences.join('；') }}</p>
        <p v-if="unknowns.length" class="muted">仍未知：{{ unknowns.join('；') }}</p>
      </template>

      <template v-else>
        <p class="muted">建议策略：{{ strategy }}</p>
        <ul class="items">
          <li v-for="(line, index) in explanations" :key="index">{{ line }}</li>
        </ul>
        <p v-if="caveats.length" class="muted">注意：{{ caveats.join('；') }}</p>
      </template>

      <button type="button" :disabled="props.canAdopt === false" @click="emit('adopt', props.candidate!)">
        采用为可编辑草案
      </button>
      <p v-if="props.canAdopt === false" class="muted small">
        这次候选当前不可采用（需处于可核对状态，且身份、预算、凭据与来源都未变化）。
      </p>
      <p class="muted small">采用只把这部分内容填进本机可修改的表单，仍需你核对后才会保存。</p>
    </template>
  </section>
</template>

<style scoped>
.suggestion { border-top: 1px solid var(--line); margin-top: 12px; padding-top: 10px; }
.suggestion h4 { font-size: 13px; margin: 0 0 4px; }
.items { margin: 6px 0; padding-left: 18px; font-size: 13px; }
.items li { margin: 2px 0; }
.muted { color: var(--muted); margin: 4px 0; }
.small { font-size: 12px; }
</style>
