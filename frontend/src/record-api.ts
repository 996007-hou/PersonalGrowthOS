import type { Proposal } from './api'

export type RecordTaskChange = 'keep' | 'in_progress' | 'done'
export type TaskState = 'todo' | 'in_progress' | 'done' | 'dropped'
export interface RecordFact {
  statement: string
  occurred_on: string | null
  timezone: 'Asia/Shanghai'
  goal_id: string | null
  task_id: string | null
  duration_minutes: number | null
  task_status: RecordTaskChange
}
export interface ConfirmedFact extends RecordFact {
  id: string; record_id: string; confirmed_action_id: string; valid: number
  goal_title: string | null; task_title: string | null
}
export interface GrowthRecord {
  id: string; raw_text: string; occurred_on: string | null; timezone: 'Asia/Shanghai'
  captured_at: string; analysis_status: 'pending' | 'analyzed' | 'failed'
  goal_id: string | null; task_id: string | null; confirmed_fact: ConfirmedFact | null
  supersedes_record_id: string | null; superseded_by_id: string | null; revision_action_id: string | null
  analysis_request: RecordAnalysisRequest | null
}
export interface RecordOption {
  option_id: string; payload_digest: string; assumptions: string[]
  changes: {
    source_record_id: string; source_digest: string; fact: RecordFact
    task_status_before: TaskState | null; task_status_after: TaskState | null
  }
  impact: {
    goal_title: string | null; task_title: string | null; estimated_minutes: number | null
    task_status_before: TaskState | null; task_status_after: TaskState | null
  }
}
export interface RecordProposal extends Omit<Proposal, 'kind' | 'options'> {
  kind: 'record_update'; options: RecordOption[]
}
export interface RecordList { items: GrowthRecord[]; total: number; revision: number }
export interface RawRevision { raw_text: string; occurred_on: string | null; timezone: 'Asia/Shanghai' }
export interface RevisionOption {
  option_id: string; payload_digest: string; assumptions: string[]
  changes: { source_record_id: string; source_digest: string; source_fact_digest: string; replacement: RawRevision; invalidated_fact_id: string | null }
  impact: { previous: RawRevision; previous_fact: ConfirmedFact | null; task_status_unchanged: true }
}
export interface RevisionProposal extends Omit<Proposal, 'kind' | 'options'> { kind: 'record_revision'; options: RevisionOption[] }
export interface RecordDetail { record: GrowthRecord; proposal: RecordProposal | RevisionProposal | null; revision: number }
export interface ConfirmRevisionResult { record: GrowthRecord; previous_record_id: string; invalidated_fact_id: string | null; action_id: string; revision: number }
export interface RecordRecognition { mode: 'local_rules'; fact: RecordFact; evidence: { field: string; text: string; value: string | number }[]; warnings: string[]; revision: number }
export type AnalysisState = 'queued' | 'ready' | 'failed' | 'stale' | 'superseded'
export interface RecordAnalysisRequest {
  id: string; record_id: string; mode: 'local_rules'; state: AnalysisState; effective_state: AnalysisState
  base_revision: number; created_at: string; finished_at: string | null; usable: boolean
  error_code: string | null; error_message: string | null; result: RecordRecognition | null
}
export interface RecordAnalysisResponse { request: RecordAnalysisRequest; revision: number }
export interface ActualTotals { records_count: number; actual_minutes: number | null; unknown_duration_count: number; zero_records_count: number }
export interface RecordProgress { from_date: string; until_date: string; days: (ActualTotals & { local_date: string })[]; summary: ActualTotals; undated: ActualTotals; revision: number }
export interface SaveRecordBody { raw_text: string; occurred_on: string | null; timezone: 'Asia/Shanghai'; expected_revision: number }
export interface SaveRecordResult { record: GrowthRecord; action_id: string; revision: number }
export interface ConfirmRecordResult {
  record_id: string; fact_id: string; goal_id: string | null; task_id: string | null
  task_status: TaskState | null; action_id: string; revision: number
}
