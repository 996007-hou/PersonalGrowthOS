<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ApiError } from '../api'
import { SEARCH_PAGE_SIZE, search } from '../search-api'
import type { GoalHit, RecordHit, SearchEntity, SearchResponse, TaskHit } from '../search-api'

defineProps<{ active: boolean; revision: number }>()
const emit = defineEmits<{
  busy: [value: boolean]
  openGoal: [term: string, goalId: string]
  openTask: [term: string, goalId: string, taskId: string]
  openRecord: [term: string, recordId: string]
}>()

// A local contract note mirrors the sibling workspaces without adding visuals.
const contract = '<!-- THESIS: 一个关键词，按目标 / 任务 / 记录分组核对来源。 OWN-WORLD: 沿用 A 深蓝导航、白色工作面与蓝色操作。 STORY: 输入关键词提交后按组查看，打开结果跳到已有详情，返回时保留词条与位置。 FIRST VIEWPORT: 一个搜索框和三个实体切换，短结果行与七项分页。 FORM: A 工作台的局部扩展，分隔行与互斥视图，不叠加汇总卡。 -->'

const keyword = ref(''), submitted = ref(''), loaded = ref(false)
const group = ref<SearchEntity>('goals'), busy = ref(false), error = ref('')
const result = ref<SearchResponse | null>(null), notice = ref('')

// Offsets per entity are kept so switching groups never loses its page.
const offsets = ref<Record<SearchEntity, number>>({ goals: 0, tasks: 0, records: 0 })
// A monotonic token retires late responses after the keyword or page changes.
let requestToken = 0
let savedScroll = 0

const labels: Record<SearchEntity, string> = { goals: '目标', tasks: '任务', records: '记录' }
const entities: SearchEntity[] = ['goals', 'tasks', 'records']
const current = computed(() => result.value?.groups[group.value])
const totalItems = computed(() => current.value?.total ?? 0)
const pages = computed(() => Math.max(1, Math.ceil(totalItems.value / SEARCH_PAGE_SIZE)))
const page = computed(() => Math.floor((offsets.value[group.value] || 0) / SEARCH_PAGE_SIZE) + 1)
const queryTooLong = computed(() => keyword.value.trim().length > 120)

function fieldLabel(hit: GoalHit | TaskHit | RecordHit) {
  const names: Record<string, string> = {
    title: '标题', description: '描述', success_criteria: '完成标准',
    raw_text: '原文', statement: '事实',
  }
  return names[(hit as { matched_field: string }).matched_field] ?? ''
}
function statusLabel(status: string) {
  const names: Record<string, string> = {
    active: '进行中', completed: '已完成', todo: '待完成',
    in_progress: '进行中', done: '已完成',
  }
  return names[status] ?? status
}
function recordLabel(hit: RecordHit) {
  return hit.fact_state === 'confirmed' ? '已核对' : hit.analysis_status === 'failed' ? '识别失败' : '待核对'
}
function explain(cause: unknown) {
  if (cause instanceof ApiError && cause.code === 'ENDPOINT_NOT_FOUND') {
    return '当前服务尚未载入统一搜索，请更新服务后重新搜索。'
  }
  if (cause instanceof ApiError) return cause.message
  return '连接中断，关键词已保留。请重试同一次搜索。'
}

// Reads one page for the current keyword and offsets. A returned page is
// clamped to the last valid one when the material shrank since it was shown.
// Returns false when the read failed, so callers never report a stale or
// missing page as a fresh, successful result.
async function read(offsetFor: Partial<Record<SearchEntity, number>> = {}, keepScroll = false) {
  const term = submitted.value
  if (!term) { result.value = null; loaded.value = true; return true }
  const token = ++requestToken
  busy.value = true; emit('busy', true); error.value = ''
  let target = { ...offsets.value, ...offsetFor }
  try {
    let response = await search({
      query: term,
      goals_offset: target.goals, tasks_offset: target.tasks,
      records_offset: target.records, limit: SEARCH_PAGE_SIZE,
    })
    const clamped = entities.map(name => {
      const size = Math.max(1, Math.ceil(response.groups[name].total / SEARCH_PAGE_SIZE))
      return Math.min(target[name], (size - 1) * SEARCH_PAGE_SIZE)
    })
    if (clamped.some((value, index) => value !== target[entities[index]!])) {
      target = { goals: clamped[0]!, tasks: clamped[1]!, records: clamped[2]! }
      response = await search({
        query: term,
        goals_offset: target.goals, tasks_offset: target.tasks,
        records_offset: target.records, limit: SEARCH_PAGE_SIZE,
      })
    }
    // A late response from an earlier keyword/page must not overwrite the newest.
    if (token !== requestToken) return false
    offsets.value = target
    result.value = response
    loaded.value = true
    if (!keepScroll) savedScroll = 0
    return true
  } catch (cause) {
    if (token === requestToken) {
      // Never let a failed read look like an empty result: drop the stale page
      // and keep the keyword so the user can retry the same search.
      result.value = null; loaded.value = true; error.value = explain(cause)
    }
    return false
  } finally {
    if (token === requestToken) { busy.value = false; emit('busy', false) }
  }
}

async function submit() {
  if (busy.value) return
  const term = keyword.value.trim()
  if (!term) { error.value = ''; notice.value = ''; submitted.value = ''; result.value = null; savedScroll = 0; return }
  if (term.length > 120) { error.value = '关键词最多 120 个字符。'; return }
  submitted.value = term; offsets.value = { goals: 0, tasks: 0, records: 0 }
  savedScroll = 0; notice.value = ''
  await read()
}

async function switchGroup(name: SearchEntity) {
  if (busy.value || group.value === name) return
  group.value = name
  await nextTick()
  document.getElementById(`search-group-${name}`)?.focus()
}

async function turnPage(change: number) {
  if (busy.value) return
  const next = offsets.value[group.value] + change * SEARCH_PAGE_SIZE
  if (next < 0 || next >= totalItems.value) return
  await read({ [group.value]: next })
}

// Opening a result re-reads the source and verifies it is still visible.
// The active keyword travels with the jump so returning restores the same page.
function openGoal(hit: GoalHit) { emit('openGoal', submitted.value, hit.id) }
function openTask(hit: TaskHit) { emit('openTask', submitted.value, hit.goal_id, hit.id) }
function openRecord(hit: RecordHit) { emit('openRecord', submitted.value, hit.id) }

// Reload reports success only when the read actually succeeded.
async function reload() {
  submitted.value = submitted.value || keyword.value.trim()
  if (!submitted.value) return
  notice.value = ''
  const ok = await read({}, true)
  if (ok) notice.value = '已按当前材料重新读取这一页。'
}

// Restores the keyword, group, page and scroll after returning from a detail.
// The caller shows the workspace first; scrolling and focus happen afterwards,
// and focus must not scroll so the saved position is preserved.
async function restore(term: string, name: SearchEntity) {
  if (!term) return
  keyword.value = term; submitted.value = term; group.value = name
  loaded.value = false
  await nextTick()
  await read({}, true)
  await nextTick()
  window.scrollTo({ top: savedScroll })
  document.getElementById(`search-group-${name}`)?.focus({ preventScroll: true })
}
function rememberScroll() { savedScroll = window.scrollY }
// The jump could not open a result. Refresh honestly instead of keeping a stale
// page — and never blame a network / read failure on the source having changed.
async function markStale(reason: 'superseded' | 'unreadable' = 'superseded') {
  notice.value = ''
  if (!submitted.value) {
    notice.value = reason === 'unreadable'
      ? '这条结果暂时读不到，请重试。'
      : '这条结果的来源已变化，请重试。'
    return
  }
  const ok = await read({}, true)
  const lead = reason === 'unreadable'
    ? '这条结果暂时读不到'
    : '这条结果的来源已变化'
  notice.value = ok
    ? `${lead}，已按当前材料刷新搜索结果。`
    : `${lead}，刷新失败；当前显示的可能不是最新结果。`
}

defineExpose({ restore, rememberScroll, markStale })

const groupsTotal = computed(() => ({
  goals: result.value?.groups.goals.total ?? 0,
  tasks: result.value?.groups.tasks.total ?? 0,
  records: result.value?.groups.records.total ?? 0,
}))
</script>

<template>
  <div class="search-workspace">
    <div hidden v-html="contract"></div>
    <div class="page-heading search-heading">
      <div><h1>搜索</h1><p class="muted">用一个关键词查找目标、任务与记录。</p></div>
      <button class="text-button" :disabled="busy || !submitted" @click="reload">重新读取</button>
    </div>

    <section class="search-surface" aria-label="统一搜索">
      <form class="search-form" @submit.prevent="submit">
        <label for="search-keyword">关键词
          <input id="search-keyword" v-model="keyword" type="search" maxlength="120"
            :disabled="busy" placeholder="例如：建模" autocomplete="off" />
        </label>
        <button class="primary" type="submit" :disabled="busy || !keyword.trim()">
          {{ busy ? '正在搜索…' : '搜索' }}
        </button>
      </form>
      <p v-if="queryTooLong" class="inline-error">关键词最多 120 个字符。</p>
      <p v-else-if="submitted" class="muted small search-summary">
        关键词「{{ submitted }}」<template v-if="result && result.query === submitted && !error">：目标 {{ groupsTotal.goals }} · 任务 {{ groupsTotal.tasks }} · 记录 {{ groupsTotal.records }}</template>
      </p>
      <p v-else class="muted small">输入关键词后提交，按目标、任务、记录分组查看。</p>
    </section>

    <p v-if="error" class="feedback error" role="alert">{{ error }}
      <button type="button" :disabled="busy" @click="reload">重试同一次搜索</button>
    </p>
    <p v-if="notice" class="feedback success" role="status">{{ notice }}</p>
    <p v-if="busy && !loaded" class="muted" role="status">正在搜索…</p>

    <template v-if="submitted && result">
      <nav class="search-tabs" aria-label="搜索范围">
        <button v-for="name in entities" :key="name" :class="{ active: group === name }"
          :aria-pressed="group === name" :disabled="busy" @click="switchGroup(name)">
          {{ labels[name] }}（{{ groupsTotal[name] }}）
        </button>
      </nav>

      <section class="search-results" :aria-label="`${labels[group]}结果`" tabindex="-1"
        :id="`search-group-${group}`">
        <div class="section-heading">
          <h2>{{ labels[group] }}</h2>
          <span v-if="current" class="muted small">{{ totalItems }} 条</span>
        </div>

        <p v-if="!totalItems" class="muted search-empty">没有与「{{ submitted }}」匹配的{{ labels[group] }}。</p>

        <template v-else>
          <button v-for="hit in current!.items as (GoalHit | TaskHit | RecordHit)[]" :key="hit.id"
            class="search-row" :data-search-id="hit.id" :disabled="busy"
            @click="group === 'goals' ? openGoal(hit as GoalHit) : group === 'tasks' ? openTask(hit as TaskHit) : openRecord(hit as RecordHit)">
            <span class="search-row-text">
              <strong>{{ 'title' in hit ? hit.title : hit.excerpt }}</strong>
              <small v-if="group === 'goals'">
                {{ statusLabel((hit as GoalHit).status) }} · 期限 {{ (hit as GoalHit).deadline }}
              </small>
              <small v-else-if="group === 'tasks'">
                {{ (hit as TaskHit).goal_title }} · {{ statusLabel((hit as TaskHit).status) }}
                <template v-if="(hit as TaskHit).due_on"> · {{ (hit as TaskHit).due_on }}</template>
              </small>
              <small v-else>
                {{ (hit as RecordHit).goal_title ?? '未关联目标' }}
                <template v-if="(hit as RecordHit).task_title"> · {{ (hit as RecordHit).task_title }}</template>
                · {{ (hit as RecordHit).occurred_on ?? '发生日期未知' }}
              </small>
              <small v-if="group !== 'records' && 'title' in hit && hit.excerpt !== hit.title" class="search-excerpt">{{ hit.excerpt }}</small>
            </span>
            <span class="search-label">
              <span class="match-field">命中{{ fieldLabel(hit) }}</span>
              <span v-if="group === 'records'" class="muted">{{ recordLabel(hit as RecordHit) }}</span>
            </span>
          </button>

          <nav v-if="pages > 1" class="search-pagination" :aria-label="`${labels[group]}分页`">
            <button :disabled="busy || offsets[group] === 0" @click="turnPage(-1)">上一页</button>
            <span>第 {{ page }} / {{ pages }} 页</span>
            <button :disabled="busy || offsets[group] + SEARCH_PAGE_SIZE >= totalItems" @click="turnPage(1)">下一页</button>
          </nav>
        </template>
      </section>
    </template>
    <p v-else-if="submitted && !busy && !error" class="muted search-empty">没有可显示的结果，请调整关键词。</p>
  </div>
</template>

<style scoped>
.search-heading { margin-bottom: 24px; }
.search-surface { background: var(--surface); padding: 24px 32px; border-radius: 12px; margin-bottom: 24px; max-width: 1000px; }
.search-form { display: flex; align-items: flex-end; gap: 16px; margin: 0; }
.search-form label { margin: 0; flex: 1; min-width: 0; }
.search-form button { flex: 0 0 auto; }
.search-summary { margin: 16px 0 0; }
.search-tabs { display: flex; flex-wrap: wrap; gap: 8px; border-bottom: 1px solid var(--line); margin-bottom: 24px; }
.search-tabs button { border: 0; border-radius: 0; background: transparent; color: var(--muted); border-bottom: 2px solid transparent; }
.search-tabs button.active { color: var(--accent); border-bottom-color: var(--accent); font-weight: 600; }
.search-results { background: var(--surface); padding: 24px 32px; border-radius: 12px; max-width: 1000px; }
.search-results:focus { outline: none; }
.search-row { display: flex; width: 100%; justify-content: space-between; align-items: flex-start; gap: 24px; padding: 18px 0; border: 0; border-bottom: 1px solid var(--line); border-radius: 0; text-align: left; background: transparent; }
.search-row:hover:not(:disabled) { background: var(--accent-soft); border-color: var(--line); }
.search-row-text { min-width: 0; flex: 1; }
.search-row strong { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; font-size: 14px; font-weight: 600; }
.search-row small { display: block; color: var(--muted); margin-top: 6px; font-size: 13px; overflow-wrap: anywhere; }
.search-excerpt { -webkit-line-clamp: 2; display: -webkit-box; -webkit-box-orient: vertical; overflow: hidden; }
.search-label { display: flex; flex-direction: column; align-items: flex-end; gap: 6px; font-size: 12px; white-space: nowrap; text-align: right; }
.match-field { color: var(--accent); }
.search-empty { padding: 20px 0 0; margin: 0; max-width: 65ch; }
.search-pagination { display: flex; justify-content: flex-end; align-items: center; gap: 16px; margin-top: 24px; font-size: 13px; }
@media (max-width: 760px) {
  .search-surface, .search-results { padding: 20px; }
  .search-form { flex-direction: column; align-items: stretch; gap: 12px; }
  .search-form button { align-self: flex-end; }
  .search-row { gap: 12px; }
  .search-label { align-items: flex-end; }
  .search-pagination { justify-content: space-between; gap: 8px; }
}
</style>
