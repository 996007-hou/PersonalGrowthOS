import { datesBetween } from './calendar-plan'
import { sha256Hex } from './draft/ui-draft-client'

export interface PdfCourse {
  id: number; title: string; date: string; weekday: number | null
  start: string; end: string; page: number; original: string
}
export interface PdfTimetable {
  document_digest: string; pages: number; entries: PdfCourse[]
  text: string; unresolved: { page: number; text: string }[]; warnings: string[]
}
const escape = (text: string) => text.replace(/\\/g,'\\\\').replace(/\r?\n/g,'\\n').replace(/;/g,'\\;').replace(/,/g,'\\,')
const clock = (value: string) => /^([01]\d|2[0-3]):[0-5]\d$/.test(value)

export async function pdfCoursesToCalendar(entries: PdfCourse[], digest: string, from: string, until: string): Promise<string> {
  const range = datesBetween(from, until)
  if (!range.length || !entries.length) throw new Error('请先设置导入范围，并至少核对一项课程。')
  const lines = ['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//PersonalGrowthOS//Reviewed PDF Timetable//ZH']
  let count = 0
  for (const entry of entries) {
    if (!entry.title.trim() || !clock(entry.start) || !clock(entry.end) || entry.end <= entry.start) throw new Error('请补全每项课程名称及起止时间；跨日课程请拆成两项。')
    if (!entry.date && (entry.weekday === null || !Number.isInteger(entry.weekday) || entry.weekday < 0 || entry.weekday > 6)) throw new Error('请为每项课程指定日期或重复星期。')
    const dates = entry.date ? range.filter(date => date === entry.date)
      : range.filter(date => (new Date(date+'T00:00:00Z').getUTCDay()+6)%7 === entry.weekday)
    if (!dates.length) throw new Error(`「${entry.title}」不在所选日期范围内，请核对。`)
    for (const date of dates) {
      if (++count > 1000) throw new Error('展开后超过 1000 项，请缩小导入范围。')
      const uid = await sha256Hex(JSON.stringify([digest,entry.id,date,entry.title,entry.start,entry.end]))
      const stamp = date.replaceAll('-','')+'T'
      lines.push('BEGIN:VEVENT','UID:pdf-'+uid+'@personalgrowthos.local','DTSTAMP:20260101T000000Z',
        'DTSTART;TZID=Asia/Shanghai:'+stamp+entry.start.replace(':','')+'00',
        'DTEND;TZID=Asia/Shanghai:'+stamp+entry.end.replace(':','')+'00',
        'SUMMARY:'+escape(entry.title.trim()),'END:VEVENT')
    }
  }
  return [...lines,'END:VCALENDAR',''].join('\r\n')
}
