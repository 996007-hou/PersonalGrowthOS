<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api, ApiError } from '../api'
import type { SavedPlan } from '../api'
import type { GrowthRecord, RecordList, RecordProgress } from '../record-api'

const props = defineProps<{ active: boolean; revision: number; plans: SavedPlan[] }>()
const emit = defineEmits<{ open: [id: string] }>()
const contract = '<!-- THESIS: 一周实际投入，能追到已保存事实的来源。 OWN-WORLD: 继承 B 瓷白工作面、湖蓝操作与分隔行。 STORY: 切周或目标，点击日期核对原记录，计算口径按需展开。 FIRST VIEWPORT: 一行周与筛选，七根实际分钟柱，下方按需查看七条来源。 FORM: 成长记录的局部扩展，未知与零分开，只汇总有效已核对时长，不拿计划估时补值。 -->'
const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date())
function addDays(value: string, count: number) { const date = new Date(value+'T00:00:00Z'); date.setUTCDate(date.getUTCDate()+count); return date.toISOString().slice(0,10) }
const start = ref(addDays(today, -((new Date(today+'T00:00:00Z').getUTCDay()+6)%7)))
const goal = ref(''), result = ref<RecordProgress | null>(null), selected = ref<string | null>(null)
const sources = ref<GrowthRecord[]>([]), total = ref(0), offset = ref(0), busy = ref(false), error = ref('')
const loadedGoal = ref('')
let generation = 0
const maximum = computed(() => Math.max(1, ...result.value?.days.map(day => day.actual_minutes ?? 0) ?? [1]))
const minuteText = (value: number | null) => value === null ? '未记录' : `${value}`
const sourceTitle = computed(() => selected.value === 'undated' ? '日期未知的确认记录（全部日期）' : selected.value ? `${selected.value} 的确认记录` : '')
async function fetchSources(requestedOffset = offset.value) {
  if (!selected.value) return null
  const query = new URLSearchParams({ limit: '7', offset: String(requestedOffset) })
  if (goal.value) query.set('goal_id', goal.value)
  if (selected.value === 'undated') query.set('undated_only', 'true'); else query.set('fact_date', selected.value)
  let value = await api<RecordList>('/api/records?'+query)
  if (requestedOffset && requestedOffset >= value.total) { requestedOffset = Math.max(0,Math.floor((value.total-1)/7)*7); query.set('offset',String(requestedOffset)); value=await api<RecordList>('/api/records?'+query) }
  return { ...value, offset: requestedOffset }
}
async function load() {
  const token = ++generation
  busy.value = true; error.value = ''
  if(result.value?.from_date!==start.value || loadedGoal.value!==goal.value) result.value=null
  try {
    const query = new URLSearchParams({ from_date: start.value })
    if (goal.value) query.set('goal_id',goal.value)
    const data = await api<RecordProgress>('/api/record-progress?'+query)
    const rows = await fetchSources()
    if (token !== generation) return
    result.value = data; loadedGoal.value=goal.value
    if (rows) { sources.value = rows.items; total.value = rows.total; offset.value = rows.offset }
  } catch (cause) { if (token===generation) error.value = cause instanceof ApiError ? cause.message : '读取失败，请重试；已保存记录保留。' }
  finally { if (token===generation) busy.value = false }
}
watch(() => [props.active, props.revision], () => { if (props.active) void load() }, { immediate: true })
async function moveWeek(count: number) { if(busy.value)return; start.value=addDays(start.value,count*7); selected.value=null; sources.value=[]; offset.value=0; await load() }
async function selectDay(day: string) { if(busy.value)return; selected.value=day; sources.value=[]; offset.value=0; await load() }
async function filterGoal() { selected.value=null; sources.value=[]; offset.value=0; await load() }
async function page(change: number) {
  if(busy.value)return
  busy.value=true; error.value=''
  try { const rows=await fetchSources(Math.max(0,offset.value+change*7)); if(rows){ sources.value=rows.items; total.value=rows.total; offset.value=rows.offset } }
  catch(cause) { error.value=cause instanceof ApiError ? cause.message : '来源读取失败，请重试。' }
  finally { busy.value=false }
}
</script>

<template>
  <div hidden v-html="contract"></div>
  <section class="actual-workspace" aria-label="周实际用时">
    <div class="actual-heading"><div><h2 id="record-progress-title" tabindex="-1">{{ start }} — {{ addDays(start,6) }}</h2><p class="muted small">已确认的实际分钟 · 点击日期查看来源</p></div><div class="actual-week"><button :disabled="busy" @click="moveWeek(-1)">上一周</button><button :disabled="busy" @click="moveWeek(1)">下一周</button></div></div>
    <label for="actual-goal" class="actual-filter">查看目标<select id="actual-goal" v-model="goal" :disabled="busy" @change="filterGoal"><option value="">全部记录（含已删除目标）</option><option v-for="plan in plans" :key="plan.goal.id" :value="plan.goal.id">{{ plan.goal.title }}</option></select></label>
    <p v-if="error" class="feedback error" role="alert">{{ error }} <button class="text-button" :disabled="busy" @click="load">重新读取</button></p>
    <p v-if="busy && !result" class="muted" role="status">正在读取实际用时…</p>
    <template v-if="result">
      <p class="actual-total"><strong>{{ result.summary.actual_minutes === null ? '本周暂无已确认用时' : `本周已记录 ${result.summary.actual_minutes} 分钟` }}</strong><span v-if="result.summary.unknown_duration_count" class="muted small">{{ result.summary.unknown_duration_count }} 条记录未填用时</span></p>
      <div class="minute-chart" role="group" aria-label="七天实际分钟">
        <button v-for="(day,index) in result.days" :key="day.local_date" class="minute-day" :class="{ selected:selected===day.local_date }" :aria-pressed="selected===day.local_date" :aria-label="`${day.local_date}，${day.actual_minutes===null ? '用时未记录' : day.actual_minutes+'分钟'}${day.unknown_duration_count ? '，另有'+day.unknown_duration_count+'条用时未知' : ''}`" :disabled="busy" @click="selectDay(day.local_date)">
          <span class="minute-value">{{ minuteText(day.actual_minutes) }}<span v-if="day.unknown_duration_count && day.actual_minutes!==null">+</span></span>
          <span class="minute-plot" aria-hidden="true"><i v-if="day.actual_minutes!==null" :style="{ height:Math.max(day.actual_minutes===0 ? 2 : 4,day.actual_minutes/maximum*112)+'px' }" :class="{ zero:day.actual_minutes===0 }"></i><span v-else class="minute-unknown">—</span></span>
          <span class="minute-weekday">{{ ['一','二','三','四','五','六','日'][index] }}</span><small>{{ day.local_date.slice(5) }}</small>
        </button>
      </div>
      <details class="actual-method"><summary>实际用时怎么算？</summary><p>只加总已保存核对的记录中填写的实际分钟。例如，保存一条实际用时120分钟的记录，这一天就增加120分钟；只保存原文或未填写用时，不会自动计入。</p><p>筛选某个目标时，只统计关联到该目标的记录；未关联记录可在“全部记录”查看。不从计划估时或完成状态推算。修改原文后的旧事实退出统计，避免重复计算；点击日期可查看每条来源。</p></details><p class="muted small actual-explainer">未填用时显示“未记录”；填0表示明确没有投入。“+”表示还有记录未填写用时。</p>
      <button v-if="result.undated.records_count" class="text-button actual-undated" :disabled="busy" @click="selectDay('undated')">日期未知：{{ result.undated.records_count }} 条 · {{ result.undated.actual_minutes===null ? '用时未知' : result.undated.actual_minutes+'分钟' }}<span v-if="result.undated.unknown_duration_count">，{{ result.undated.unknown_duration_count }} 条未填用时</span>（未计入本周）</button>
      <section v-if="selected" class="actual-sources" aria-label="统计来源"><div class="section-heading"><h3>{{ sourceTitle }}</h3><span class="muted small">{{ total }} 条</span></div><p v-if="!busy && !sources.length" class="muted small">这天还没有已确认记录。</p><button v-for="record in sources" :key="record.id" :data-source-id="record.id" class="actual-source" :disabled="busy" @click="emit('open',record.id)"><span><strong>{{ record.confirmed_fact?.statement }}</strong><small>{{ record.confirmed_fact?.goal_title ?? '未关联目标' }} · {{ record.confirmed_fact?.duration_minutes===null ? '用时未记录' : record.confirmed_fact?.duration_minutes+'分钟' }}</small></span><span aria-hidden="true">›</span></button><nav v-if="total>7" class="actual-pagination" aria-label="统计来源分页"><button :disabled="busy || offset===0" @click="page(-1)">上一页</button><span>第 {{ Math.floor(offset/7)+1 }} / {{ Math.ceil(total/7) }} 页</span><button :disabled="busy || offset+7>=total" @click="page(1)">下一页</button></nav></section>
    </template>
  </section>
</template>

<style scoped>
.actual-workspace { background:var(--surface);padding:24px 32px;border-radius:12px;max-width:1000px; }
.actual-heading { display:flex;align-items:flex-start;justify-content:space-between;gap:24px; }
.actual-heading p { margin:0; }.actual-heading h2 { font-size:18px; }
.actual-week { display:flex;gap:8px;flex:0 0 auto; }.actual-week button { font-size:13px; }
.actual-filter { max-width:420px;margin:24px 0;font-size:13px; }
.actual-filter select { font:inherit;min-height:44px;width:100%;padding:10px 12px;border:1px solid #acb9ca;border-radius:6px;color:var(--ink);background:var(--surface); }
.actual-filter select:focus-visible { outline:3px solid #4d83cc;outline-offset:3px; }
.actual-total { display:flex;flex-wrap:wrap;align-items:baseline;gap:12px;margin:24px 0 16px; }
.actual-total strong { font-size:16px;font-weight:600; }
.minute-chart { display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:8px; }
.minute-day { display:flex;flex-direction:column;align-items:center;padding:8px 4px;min-width:0;border-color:transparent;font-size:14px; }
.minute-day.selected { background:var(--accent-soft);border-color:var(--accent); }
.minute-value { min-height:22px;white-space:nowrap;font-size:13px; }
.minute-plot { height:120px;display:flex;justify-content:center;align-items:flex-end;width:100%;border-bottom:1px solid var(--line); }
.minute-plot i { display:block;background:var(--accent);width:45%;max-width:40px;border-radius:3px 3px 0 0; }
.minute-plot i.zero { background:var(--muted);width:50%; }.minute-unknown { color:var(--muted); }
.minute-weekday { margin-top:8px; }.minute-day small { font-size:12px;color:var(--muted); }
.actual-explainer { margin:20px 0 0; }.actual-undated { display:block;margin-top:16px;text-align:left; }
.actual-sources { margin-top:24px;border-top:1px solid var(--line);padding-top:24px; }
.actual-source { display:flex;align-items:center;justify-content:space-between;gap:16px;padding:16px 0;width:100%;text-align:left;border:0;border-bottom:1px solid var(--line);border-radius:0; }
.actual-source span:first-child { min-width:0; }.actual-source strong { display:block;overflow-wrap:anywhere;font-size:14px;font-weight:600; }.actual-source small { display:block;color:var(--muted);margin-top:6px;font-size:13px; }
.actual-pagination { display:flex;justify-content:flex-end;align-items:center;gap:16px;margin-top:24px;font-size:13px; }
@media(max-width:760px) { .actual-workspace { padding:20px; }.actual-heading { flex-direction:column;gap:12px; }.minute-chart { gap:2px; }.minute-day { padding:8px 1px; }.minute-value { font-size:11px; }.minute-day small { font-size:10px; }.actual-pagination { justify-content:space-between;gap:8px; } }
</style>
