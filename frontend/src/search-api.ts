import { api } from './api'

export type SearchEntity = 'goals' | 'tasks' | 'records'

export interface GoalHit {
  id: string
  title: string
  status: 'active' | 'completed'
  deadline: string
  excerpt: string
  matched_field: 'title' | 'description' | 'success_criteria'
}

export interface TaskHit {
  id: string
  goal_id: string
  goal_title: string
  title: string
  status: 'todo' | 'in_progress' | 'done'
  due_on: string | null
  excerpt: string
  matched_field: 'title'
}

export interface RecordHit {
  id: string
  goal_id: string | null
  task_id: string | null
  goal_title: string | null
  task_title: string | null
  occurred_on: string | null
  analysis_status: 'pending' | 'analyzed' | 'failed'
  fact_state: 'confirmed' | 'unconfirmed'
  excerpt: string
  matched_field: 'raw_text' | 'statement'
}

export interface SearchGroup<T> {
  items: T[]
  total: number
  offset: number
  limit: number
}

export interface SearchGroups {
  goals: SearchGroup<GoalHit>
  tasks: SearchGroup<TaskHit>
  records: SearchGroup<RecordHit>
}

export interface SearchResponse {
  query: string
  groups: SearchGroups
  revision: number
}

export interface SearchParams {
  query: string
  goals_offset?: number
  tasks_offset?: number
  records_offset?: number
  limit?: number
}

export const SEARCH_PAGE_SIZE = 7

export function search(params: SearchParams): Promise<SearchResponse> {
  const query = new URLSearchParams()
  query.set('query', params.query)
  query.set('limit', String(params.limit ?? SEARCH_PAGE_SIZE))
  if (params.goals_offset) query.set('goals_offset', String(params.goals_offset))
  if (params.tasks_offset) query.set('tasks_offset', String(params.tasks_offset))
  if (params.records_offset) query.set('records_offset', String(params.records_offset))
  return api<SearchResponse>(`/api/search?${query.toString()}`)
}
