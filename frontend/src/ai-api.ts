/**
 * AI-foundation DTOs and API wrappers (R1 §6). Owner: WorkBuddy.
 *
 * Preparations is a POST without a server-side Key dependency: the existing
 * api<T>() helper only sends a POST when a key is present, so the body's
 * request_id doubles as the transport nonce in the Idempotency-Key header
 * (agreed with Codex). The route ignores that header for business identity —
 * the body's request_id remains the only idempotency identity (R1 §5).
 */

import { api, ApiError, commandSender, postJson } from './api'

export type AiPurpose = 'goal_plan' | 'record_facts' | 'recovery_plan'
export type AiMode = 'unconfigured' | 'local_draft' | 'test_fixture' | 'live'
export type AiState =
  | 'prepared' | 'sending' | 'ready' | 'failed' | 'unknown' | 'cancelled' | 'stale'
export type AiChargeState = 'reserved' | 'settled' | 'unverified' | null

export interface BudgetSnapshot {
  settings_version: number
  currency: 'CNY' | 'USD' | null
  cycle_limit_micros: number | null
  per_call_limit_micros: number | null
  period: string
  settled_micros: number
  reserved_micros: number
  available_micros: number | null
  unverified_count: number
  blocked: boolean
}

export interface AiMaterial {
  purpose: AiPurpose
  input_text: string
  goals: { id: string; title: string; deadline: string; success_criteria: string }[]
  revision: number
  material_digest: string
}

export interface AiSettings {
  mode: AiMode
  provider: string | null
  model: string | null
  has_credential: boolean
  credential_generation: string | null
  credential_supported: boolean
  sendable: boolean
  missing: string[]
  budget: BudgetSnapshot
  revision: number
}

export interface AiPreparation {
  job_id: string
  mode: Exclude<AiMode, 'unconfigured'>
  material: AiMaterial
  material_digest: string
  request_digest: string
  expires_at: string
  settings_version: number
  sendable: boolean
  missing: string[]
  frozen_request: Record<string, unknown> | null
  revision: number
}

export interface AiJobStatus {
  job_id: string
  mode: Exclude<AiMode, 'unconfigured'>
  state: AiState
  request_digest: string
  result: ({ kind: string; summary: string } & Record<string, unknown>) | null
  charge_state: AiChargeState
  error_code: string | null
  message: string
  revision: number
}

export interface BudgetPlanCommand {
  expected_settings_version: number
  currency: 'CNY' | 'USD' | null
  cycle_limit_micros: number | null
  per_call_limit_micros: number | null
}

export interface SendCommand {
  request_digest: string
  expected_settings_version: number
  acknowledge_send: true
}

export const PURPOSES: { value: AiPurpose; label: string }[] = [
  { value: 'goal_plan', label: '整理一个新目标' },
  { value: 'record_facts', label: '核对一条记录（本阶段仅手输正文）' },
  { value: 'recovery_plan', label: '帮我整理安排' },
]

export const MISSING_LABELS: Record<string, string> = {
  service: '未选择服务',
  quote: '缺少已核对报价',
  credential: '未配置凭据',
  budget_plan: '未保存预算计划',
}

/** Server-side deterministic rejections: the command was processed and refused. */
// Ledger unavailability can occur after admission; retain the original command
// until its outcome is recovered, including when the HTTP response is a 503.
export const DEFINITIVE_AI_ERRORS = new Set([
  'AI_IDEMPOTENCY_CONFLICT', 'AI_PREPARATION_INVALID', 'AI_JOB_NOT_FOUND',
  'AI_BUDGET_CONFLICT', 'AI_BUDGET_EXHAUSTED', 'AI_SEND_UNAVAILABLE',
  'REVISION_CONFLICT', 'VALIDATION_ERROR',
  // H02 credential writes: a stale generation, a malformed/empty key are definitive rejections.
  // AI_CREDENTIAL_UNAVAILABLE (503) is deliberately absent: the write may have landed, so the form
  // only re-reads the status instead of asking the user to retry a save.
  'CREDENTIAL_GENERATION_CONFLICT', 'AI_CREDENTIAL_INVALID', 'AI_CREDENTIAL_MISSING',
])

export function aiErrorText(error: unknown): string {
  return error instanceof ApiError ? error.message : '本地服务暂时不可用。'
}

export function isDefinitiveAiError(error: unknown): boolean {
  return error instanceof ApiError && DEFINITIVE_AI_ERRORS.has(error.code)
}

/** H02 local credential status (frozen R1 shape plus the platform support flag). */
export interface CredentialStatus {
  has_credential: boolean
  credential_generation: string
  supported: boolean
}

export function credentialStatus(): Promise<CredentialStatus> {
  return api<CredentialStatus>('/api/ai/credential')
}

/**
 * Save the provider key in the local secure store. Uses expected_generation as a CAS token, so a
 * second window holding a stale generation gets a conflict instead of overwriting.
 */
export function saveCredential(key: string, expected_generation: string): Promise<CredentialStatus> {
  return postJson<CredentialStatus>('/api/ai/credential', { key, expected_generation })
}

/** Clear the stored key; the store keeps a fresh random generation tombstone. */
export function clearCredential(expected_generation: string): Promise<CredentialStatus> {
  return postJson<CredentialStatus>('/api/ai/credential/clear', { expected_generation })
}

export async function aiSettings(): Promise<AiSettings> {
  return api<AiSettings>('/api/ai/settings')
}

/** H05 live stage: trial (3 CNY cumulative) or monthly (20 CNY per natural month). */
export interface LiveStage {
  stage: 'trial' | 'monthly'
  policy_version: number
  cumulative_settled_micros: number
  pending_micros: number
  stage_available_micros: number
  trial_cap_micros: number
  monthly_cap_micros: number
  per_call_cap_micros: number
}

export function liveStage(): Promise<LiveStage> {
  return api<LiveStage>('/api/ai/budget-stage')
}

export interface LiveStageCommand {
  expected_settings_version: number
  expected_policy_version: number
  acknowledge: true
}

/** One explicit trial -> monthly confirmation; the idempotency key comes from commandSender. */
export function liveStageSender() {
  const send = commandSender()
  return (body: LiveStageCommand) => send<LiveStage & { revision: number }>('/api/ai/budget-stage', body)
}

export function budgetSender() {
  const send = commandSender()
  return (body: BudgetPlanCommand) => send<AiSettings>('/api/ai/settings', body)
}

/** Entry identity: which saved record, recovery scope or verified memory round this draft is for. */
export interface AiEntry {
  purpose: AiPurpose
  /** The text the user already wrote for this item, so the AI draft starts from it. */
  input_text?: string | null
  record_id?: string | null
  recovery_scope?: Record<string, unknown> | null
  context?: Record<string, unknown> | null
}

export async function createPreparation(body: {
  request_id: string
  purpose: AiPurpose
  input_text: string
  selected_goal_ids: string[]
  expected_revision: number
  record_id?: string | null
  recovery_scope?: Record<string, unknown> | null
  context?: Record<string, unknown> | null
}): Promise<AiPreparation> {
  // request_id as transport nonce (agreed): the route has no Key dependency;
  // business idempotency identity is body.request_id itself (R1 §5/§6).
  return api<AiPreparation>('/api/ai/preparations', body, body.request_id)
}

export async function sendJob(jobId: string, body: SendCommand, key: string): Promise<AiJobStatus> {
  return api<AiJobStatus>(`/api/ai/jobs/${jobId}/send`, body, key)
}

export async function aiJobStatus(jobId: string): Promise<AiJobStatus> {
  return api<AiJobStatus>(`/api/ai/jobs/${jobId}`)
}

export async function cancelJob(
  jobId: string, body: { request_digest: string }, key: string,
): Promise<AiJobStatus> {
  return api<AiJobStatus>(`/api/ai/jobs/${jobId}/cancel`, body, key)
}

const MICRO = 1_000_000

/** Exact string → micros conversion; never via float accumulation. */
export function microsFromInput(text: string): number | null {
  const trimmed = text.trim()
  if (!/^\d{1,13}(\.\d{1,2})?$/.test(trimmed)) return null
  const [whole, fraction = ''] = trimmed.split('.')
  const micros = BigInt(whole) * BigInt(MICRO)
    + BigInt((fraction + '00').slice(0, 2)) * BigInt(10_000)
    + BigInt((fraction.slice(2) + '0000').slice(0, 4))
  if (micros > BigInt(2 ** 53 - 1)) return null
  return Number(micros)
}

export function formatMicros(micros: number | null): string {
  if (micros === null) return '未设置'
  if (micros === 0) return '0'
  const whole = Math.floor(micros / MICRO)
  const fraction = String(micros % MICRO).padStart(6, '0').replace(/0+$/, '') || '0'
  return `${whole}.${fraction}`
}

/** Exact micros → editable string; sub-cent precision stays fully exact. */
export function microsToInput(micros: number): string {
  const whole = Math.floor(micros / MICRO)
  if (micros % 10_000 === 0) {
    return `${whole}.${String((micros % MICRO) / 10_000).padStart(2, '0')}`
  }
  return `${whole}.${String(micros % MICRO).padStart(6, '0').replace(/0+$/, '')}`
}

export const CURRENCY_SYMBOLS: Record<string, string> = { CNY: '¥', USD: '$' }
