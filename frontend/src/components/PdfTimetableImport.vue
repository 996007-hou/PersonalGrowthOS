<script setup lang="ts">
import { ref, watch } from 'vue'
import { apiUpload } from '../api'
import { pdfCoursesToCalendar, type PdfTimetable, type PdfCourse } from '../pdf-timetable'
const props = defineProps<{ from: string; until: string; disabled: boolean }>()
const emit = defineEmits<{ ready: [payload: { filename: string; content: string }]; busy: [value: boolean]; draft: [value: boolean] }>()
const result = ref<PdfTimetable | null>(null), filename = ref(''), error = ref(''), busy = ref(false), reviewed = ref(false)
const entries = ref<PdfCourse[]>([])
watch(entries, () => { reviewed.value=false; emit('draft', !!result.value) }, { deep:true })
watch(() => [props.from,props.until], () => { reviewed.value=false })
async function select(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file) return
  error.value=''; result.value=null; entries.value=[]; emit('draft',false)
  if (!file.name.toLowerCase().endsWith('.pdf') || file.size>8*1024*1024) { error.value='请选择不超过 8 MB 的 PDF 课表。'; return }
  busy.value=true; emit('busy',true); filename.value=file.name
  try {
    result.value=await apiUpload<PdfTimetable>('/api/calendar-pdf/recognize',file,'PDF 读取未完成，原课表保持不变，请重新选择文件。')
    entries.value=result.value.entries.map(entry=>({...entry}))
    emit('draft',true)
  } catch(cause) { error.value=cause instanceof Error ? cause.message : 'PDF 识别失败，请重新导出文字版课表。' }
  finally { busy.value=false; emit('busy',false) }
}
async function adopt() {
  if (!result.value || !reviewed.value) return
  error.value=''; busy.value=true; emit('busy',true)
  try { const content=await pdfCoursesToCalendar(entries.value,result.value.document_digest,props.from,props.until); emit('ready',{filename:filename.value+'.ics',content}); emit('draft',false); result.value=null }
  catch(cause) { error.value=cause instanceof Error ? cause.message : '请补全并核对课程。' }
  finally { busy.value=false; emit('busy',false) }
}
function add() { entries.value.push({id:Math.max(0,...entries.value.map(e=>e.id))+1,title:'',date:'',weekday:null,start:'',end:'',page:1,original:'手动补充'}) }
function cancel() { result.value=null;entries.value=[];reviewed.value=false;emit('draft',false) }
</script>
<template>
  <section class="pdf-import" aria-label="PDF 课表识别">
    <label>PDF 课表（文字版，最多 8 MB / 12 页）<input type="file" accept=".pdf,application/pdf" :disabled="disabled || busy" @change="select"></label>
    <p class="muted small">文件只在本机识别。扫描件暂需先进行 OCR；识别后先补全课程，再预览保存。</p>
    <p v-if="busy" role="status">正在读取 PDF…</p><p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <template v-if="result">
      <h3>先核对识别结果 · {{ entries.length }} 项</h3>
      <p v-for="warning in result.warnings" :key="warning" class="muted small">{{ warning }}</p>
      <p v-if="!entries.length" class="import-guidance">未能自动确定课程的日期与钟点。下方可查看提取文字，并手动补全课程；不能把这份文件当作没有课程。</p>
      <div v-for="(entry,index) in entries" :key="entry.id" class="pdf-course-row">
        <label>课程 {{ index+1 }}<input v-model="entry.title" maxlength="160" :disabled="busy || disabled"></label>
        <label>日期（只上一次）<input v-model="entry.date" type="date" :min="from" :max="until" :disabled="busy || disabled"></label>
        <label>或每周重复<select v-model="entry.weekday" :disabled="busy || disabled || !!entry.date"><option :value="null">请选择星期</option><option v-for="(label,day) in ['周一','周二','周三','周四','周五','周六','周日']" :key="day" :value="day">{{ label }}</option></select></label>
        <label>开始<input v-model="entry.start" type="time" :disabled="busy || disabled"></label><label>结束<input v-model="entry.end" type="time" :disabled="busy || disabled"></label>
        <button type="button" :disabled="busy || disabled" @click="entries.splice(index,1)">移除此项</button>
        <small class="pdf-original">第 {{ entry.page }} 页 · {{ entry.original }}</small>
      </div>
      <button type="button" :disabled="busy || disabled || entries.length>=200" @click="add">＋ 补充课程</button>
      <details v-if="result.unresolved.length"><summary>需要人工核对的文字（{{ result.unresolved.length }} 处）</summary><p v-for="(row,index) in result.unresolved" :key="index" class="muted small">第 {{ row.page }} 页：{{ row.text }}</p></details>
      <details><summary>查看 PDF 提取文字</summary><pre>{{ result.text }}</pre></details>
      <label class="check-label"><input v-model="reviewed" type="checkbox" :disabled="busy || disabled"><span>我已逐项核对，星期课程在所选范围每周重复；未识别课程已补全。</span></label>
      <div class="pdf-actions"><button type="button" :disabled="busy" @click="cancel">取消 PDF 识别</button><button type="button" class="primary" :disabled="busy || disabled || !reviewed || !entries.length" @click="adopt">使用这些课程，继续预览</button></div>
    </template>
  </section>
</template>
<style scoped>
.pdf-import { margin:16px 0; }.pdf-course-row { display:grid;grid-template-columns:minmax(160px,1.5fr) 150px 125px 110px 110px auto;gap:12px;align-items:center;padding:16px 0;border-bottom:1px solid var(--line) }.pdf-course-row label{margin:0;font-size:12px}.pdf-original{grid-column:1/-1;color:var(--muted);overflow-wrap:anywhere}.pdf-actions{display:flex;justify-content:space-between;gap:16px;margin-top:20px}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:300px;overflow:auto;font:inherit;font-size:12px}details{margin:16px 0}.check-label{margin-top:20px}@media(max-width:1100px){.pdf-course-row{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:600px){.pdf-course-row{grid-template-columns:minmax(0,1fr)}}
</style>
