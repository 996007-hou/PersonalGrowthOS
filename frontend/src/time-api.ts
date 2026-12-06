export interface TimeRule {
  rule_key: string; title: string; days: number[]; start: number; end: number;
  from_date: string; until_date: string; interval: number; active: boolean;
  excluded_dates: string[]; teacher: string; location: string; week_label: string;
  periods: number[]; review_notes: string[]
}
export interface TimeSource {
  source_id: string | null; origin_key: string | null; name: string;
  kind: 'course' | 'work' | 'rest'; enabled: boolean; from_date: string; until_date: string;
  requires_coverage: boolean; origin: string; notes: string[]; rules: TimeRule[];
  calendar?: { events: ImportedEvent[]; coverage_ranges: { from_date: string; until_date: string }[]; content_digest: string; floating_timezone: 'Asia/Shanghai' | 'UTC' | null }
}
export interface TimeProfile {
  timezone: 'Asia/Shanghai'; from_date: string; until_date: string; limits: number[];
  windows: { start: number; end: number }[][]; light_enabled: boolean; light_limit: number;
  busy_threshold: number; buffer_minutes: number; minimum_block: number
}
export interface TimeSettings { profile: TimeProfile | null; sources: TimeSource[]; revision: number; budget_mode: 'manual_net' | 'per_date' }
export interface CalendarDay {
  local_date: string; coverage_known: boolean; unknown_sources: string[];
  events: (TimeRule & { source_id: string; kind: TimeSource['kind']; all_day?: boolean; transparent?: boolean })[]
  tasks: CalendarTask[]; budget?: import('./budget-api').SavedBudget | null
}
export interface ImportedEvent {
  instance_key: string; uid: string; recurrence_id: string; local_date: string; title: string;
  start: number; end: number; all_day: boolean; transparent: boolean; location: string
}
export interface CalendarTask { task_id: string; title: string; status: string; goal_id: string; goal_title: string; goal_status: string; planned_minutes: number; order: number; start_minute?: number | null; end_minute?: number | null }
export interface TimeProposal {
  id: string; kind: 'time_settings'; state: string; base_revision: number; expires_at: string;
  options: { option_id: string; payload_digest: string; changes: { profile: TimeProfile | null; sources: TimeSource[] };
    assumptions: string[]; impact: { profile_changed: boolean; availability_changed: false; plans_changed: false;
      sources: { name: string; change: string; enabled: boolean; rule_count: number; active_rule_count: number; event_count: number }[] } }[]
}
