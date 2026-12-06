import { consumeDesktopLaunch } from './desktop'

export interface CapacityDay { local_date: string; available_minutes: number }
export interface GoalDraft {
  title: string; description: string; deadline: string; timezone: 'Asia/Shanghai'; success_criteria: string
}
export interface TaskDraft {
  task_key: string; title: string; task_type: string; estimated_minutes: number;
  estimate_source: 'mock' | 'user' | 'ai_candidate'; priority: number; depends_on: string[]; due_on: string | null
}
export interface Allocation {
  task_key: string; local_date: string; planned_minutes: number; order: number; locked: boolean
}
export interface ClockAllocation { start_minute?: number | null; end_minute?: number | null }
export interface PlanEdit { goal: GoalDraft; tasks: TaskDraft[]; availability_days: CapacityDay[] }
export interface GoalChanges extends PlanEdit { allocations: Allocation[] }
export interface Option {
  option_id: string; changes: GoalChanges; assumptions: string[];
  impact: { required_minutes: number; available_minutes: number; reserved_minutes: number; scheduled_minutes: number };
  payload_digest: string
}
export interface Proposal {
  id: string; kind: 'goal_plan'; state: 'needs_input' | 'pending' | 'applied' | 'rejected' | 'superseded' | 'expired';
  base_revision: number; expires_at: string; options: Option[]; missing_fields: string[]
}
export interface GoalSummary {
  id: string; title: string; status: string; deadline: string; timezone: string; current_plan_version_id: string | null
}
export interface SavedTask extends Omit<TaskDraft, 'task_key'> {
  id: string; status: 'todo' | 'in_progress' | 'done' | 'dropped'; remaining_minutes: number | null
}
export interface SavedPlan {
  goal: GoalDraft & GoalSummary; tasks: SavedTask[]; revision: number;
  current_plan: { id: string; version: number; snapshot: { availability_days?: CapacityDay[]; allocations: (Omit<Allocation, 'task_key'> & ClockAllocation & { task_id: string })[] } }
}
let csrf = ''
export class ApiError extends Error {
  constructor(public code: string, message: string, public details: Record<string, unknown> = {}) { super(message) }
}
/**
 * Outcome of a sent write is unknown: the local service may still have applied it.
 * Only the preserved request identity (same Idempotency-Key + same body) can settle it.
 */
export function isUnknownOutcome(error: unknown): boolean {
  return error instanceof ApiError && (error.code === 'REQUEST_OUTCOME_UNKNOWN' || error.details.outcome_unknown === true)
}
/** Connectivity diagnosis only; this does not establish whether a write was applied. */
export function isUnreachable(error: unknown): boolean {
  return error instanceof ApiError && ['SERVICE_UNREACHABLE', 'SERVICE_UNREADABLE', 'REQUEST_TIMEOUT', 'REQUEST_CANCELLED'].includes(error.code)
}
export interface RequestOptions { signal?: AbortSignal }
function combinedSignal(timeoutMs: number, user?: AbortSignal): { signal: AbortSignal; done: (reason?: unknown) => void; timedOut: () => boolean } {
  const controller = new AbortController()
  let timedOut = false
  const timer = setTimeout(() => { timedOut = true; controller.abort() }, timeoutMs)
  const onUserAbort = () => controller.abort()
  if (user) {
    if (user.aborted) controller.abort()
    else user.addEventListener('abort', onUserAbort, { once: true })
  }
  return {
    signal: controller.signal,
    done() { clearTimeout(timer); user?.removeEventListener('abort', onUserAbort) },
    timedOut: () => timedOut,
  }
}
function transportFailure(cause: unknown, timedOut: boolean, cancelled: boolean, sentWrite: boolean): ApiError {
  if (cause instanceof ApiError) return cause
  const details = { outcome_unknown: sentWrite }
  if (cancelled && !timedOut) {
    return new ApiError('REQUEST_CANCELLED', '已停止等待本机服务。', details)
  }
  if (timedOut) {
    return new ApiError('REQUEST_TIMEOUT', '本机服务响应超时。', details)
  }
  if (cause instanceof Error && cause.name === 'TimeoutError') {
    return new ApiError('REQUEST_TIMEOUT', '本机服务响应超时。', details)
  }
  return new ApiError('SERVICE_UNREACHABLE', '未能取得本地服务响应。输入已保留。', details)
}
export async function startSession(): Promise<void> {
  const meta = document.querySelector<HTMLMetaElement>('meta[name="pgo-launch-token"]')
  const desktopToken = consumeDesktopLaunch()
  const launchToken = desktopToken ?? meta?.content
  meta?.remove()
  if (!launchToken) throw new ApiError('LAUNCH_REQUIRED', '请从 PersonalGrowthOS 应用或项目启动器重新打开。')
  const response = await fetch('/api/session', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ launch_token: launchToken }), credentials: 'same-origin', signal: AbortSignal.timeout(10000),
  })
  const data = await response.json()
  if (!response.ok) throw new ApiError(data.error?.code ?? 'SESSION_REQUIRED', data.error?.message ?? '连接失败，请刷新页面。')
  csrf = data.csrf_token
}
export async function api<T>(path: string, body?: unknown, key?: string, options?: RequestOptions): Promise<T> {
  const request = combinedSignal(15000, options?.signal)
  let sentWrite = false
  try {
    const encoded = body === undefined ? undefined : JSON.stringify(body)
    if (request.signal.aborted) throw new ApiError('REQUEST_NOT_SENT', '请求尚未发出，已停止本次操作。')
    let response: Response
    try {
      sentWrite = !!key
      response = await fetch(path, {
        method: key ? 'POST' : 'GET', credentials: 'same-origin',
        headers: { 'X-PGO-CSRF': csrf, ...(key ? { 'Idempotency-Key': key, 'Content-Type': 'application/json' } : {}) },
        body: encoded, signal: request.signal,
      })
    } catch (cause) {
      throw transportFailure(cause, request.timedOut(), !!options?.signal?.aborted, sentWrite)
    }
    let data: unknown
    try { data = await response.json() }
    catch {
      // The service answered with something unreadable: never treat it as success.
      throw new ApiError(response.status >= 500 ? 'SERVICE_UNAVAILABLE' : 'SERVICE_UNREADABLE',
        response.status >= 500 ? '本地服务暂时不可用。' : '本地服务返回了无法识别的内容。', { outcome_unknown: sentWrite })
    }
    if (!response.ok) {
      const failure = data as { error?: { code?: string; message?: string; details?: Record<string, unknown> } }
      throw new ApiError(failure.error?.code ?? (response.status === 404 ? 'ENDPOINT_NOT_FOUND' : 'SERVICE_UNAVAILABLE'),
        failure.error?.message ?? '本地服务暂时不可用。', { ...failure.error?.details, outcome_unknown: sentWrite && response.status >= 500 })
    }
    return data as T
  } catch (cause) {
    if (cause instanceof ApiError) throw cause
    throw transportFailure(cause, request.timedOut(), !!options?.signal?.aborted, sentWrite)
  } finally {
    request.done()
  }
}
/**
 * POST without an Idempotency-Key. H02 credential writes are deliberately outside the generic
 * receipt flow: a replayed save must conflict on its stale generation instead of replaying a stored
 * response, and the routes take no key. Session/CSRF/Origin still apply exactly as for api().
 */
export async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(path, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'X-PGO-CSRF': csrf, 'Content-Type': 'application/json' },
    body: JSON.stringify(body), signal: AbortSignal.timeout(15000),
  })
  const data = await response.json()
  if (!response.ok) throw new ApiError(data.error?.code ?? 'SERVICE_UNAVAILABLE', data.error?.message ?? '本地服务暂时不可用。', data.error?.details)
  return data as T
}
export function commandSender() {
  let previous = '', key = ''
  return async function send<T>(path: string, body?: unknown): Promise<T> {
    const content = JSON.stringify([path, body ?? null])
    if (content !== previous) { previous = content; key = crypto.randomUUID() }
    const response = await api<T>(path, body, key)
    previous = ''; key = ''
    return response
  }
}
/** Stable request identity for a write whose outcome may become unknown. */
export function newRequestId(): string { return crypto.randomUUID() }

async function fileFailure(response: Response): Promise<ApiError> {
  let data: { error?: { code?: string; message?: string; details?: Record<string, unknown> } } = {}
  try { data = await response.json() } catch { /* A failed transfer can have an empty response. */ }
  return new ApiError(data.error?.code ?? 'SERVICE_UNAVAILABLE',
    data.error?.message ?? '文件传输未完成，请保留所选文件并重试。', data.error?.details)
}

export async function apiDownload(path: string): Promise<{ blob: Blob; filename: string }> {
  try {
    const response = await fetch(path, {
      credentials: 'same-origin', headers: { 'X-PGO-CSRF': csrf }, signal: AbortSignal.timeout(60000),
    })
    if (!response.ok) throw await fileFailure(response)
    const disposition = response.headers.get('Content-Disposition') ?? ''
    const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
    let filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] ?? 'pgo-download.bin'
    if (encoded) { try { filename = decodeURIComponent(encoded) } catch { /* Keep the safe fallback. */ } }
    if (!/^[a-zA-Z0-9._-]{1,200}$/.test(filename)) filename = 'pgo-download.bin'
    return { blob: await response.blob(), filename }
  } catch (cause) {
    if (cause instanceof ApiError) throw cause
    throw new ApiError('FILE_TRANSFER_FAILED', '下载未完成，请重新下载同一份文件。')
  }
}

export async function apiUpload<T>(path: string, file: Blob, failureMessage = '备份文件未能完成校验，当前资料保持，请重新校验。'): Promise<T> {
  try {
    const response = await fetch(path, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'X-PGO-CSRF': csrf, 'Content-Type': 'application/octet-stream' },
      body: file, signal: AbortSignal.timeout(60000),
    })
    if (!response.ok) throw await fileFailure(response)
    return await response.json() as T
  } catch (cause) {
    if (cause instanceof ApiError) throw cause
    throw new ApiError('FILE_TRANSFER_FAILED', failureMessage)
  }
}
