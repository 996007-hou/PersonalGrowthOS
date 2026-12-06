// 数据管理 DTO 与调用封装（R1 §3.2/§3.3）。只封装，不改根 api.ts；
// apiDownload/apiUpload 由 Codex 维护（GET+CSRF 下载 / octet-stream 上传）。
import { api, apiDownload, apiUpload, ApiError } from './api'

export interface Artifact {
  id: string
  kind: 'export' | 'backup' | 'safety'
  filename: string
  size_bytes: number
  sha256: string
  created_at: string
}

export interface SnapshotInfo {
  revision: number
  content_digest: string
  schema_version: number
  migrations: { version: string; checksum: string }[]
  counts: Record<string, number>
}

export interface MaintenanceLimits {
  database_bytes: number
  upload_bytes: number
  preview_seconds: number
}

export interface MaintenanceListing {
  revision: number
  artifacts: Artifact[]
  total: number
  page: number
  page_size: number
  limits: MaintenanceLimits
}

export interface RestorePreview {
  operation_id: string
  request_digest: string
  expires_at: string
  live: SnapshotInfo
  backup: SnapshotInfo
  candidate_digest: string
  upgrade_from: number | null
  upgrade_to: number | null
  warnings: string[]
  revision: number
}

export interface RestoreResult {
  operation_id: string
  action_id: string
  state: 'applied'
  revision: number
  backup_revision: number
  safety_filename: string
  candidate_digest: string
  safety_artifact?: Artifact
}

export interface RestoreStatus {
  operation_id: string
  state: 'ready' | 'applied' | 'failed' | 'unknown' | 'expired'
  result: RestoreResult | null
  message: string
  // 资料库暂不可读时后端允许为 null；未知分支不得据此推进版本。
  revision: number | null
}

export type ExportScope = 'goals' | 'records' | 'facts' | 'memories'

export const EXPORT_SCOPES: { id: ExportScope; label: string; hint: string }[] = [
  { id: 'goals', label: '目标与安排', hint: '目标、任务与阶段摘要' },
  { id: 'records', label: '成长记录', hint: '当前原文与历史版数' },
  { id: 'facts', label: '有效确认事实', hint: '当前有效的事实条目' },
  { id: 'memories', label: '有效记忆', hint: '来源有效且未停用、未删除的确认记忆' },
]

// 确认请求的失败里，这些编码代表“服务端已裁定本次未生效”，可重新校验；
// MAINTENANCE_STATE_INVALID 表示回执无法核对，必须继续查询而不是宣称资料没恢复。
export const DEFINITIVE_CONFIRM_ERRORS = new Set([
  'IDEMPOTENCY_CONFLICT', 'RESTORE_STALE', 'REVISION_CONFLICT', 'RESTORE_EXPIRED',
  'VALIDATION_ERROR', 'BACKUP_INVALID', 'BACKUP_FAILED', 'PREVIEW_EXISTS',
  'RESTORE_NOT_APPLIED',
  'RESTORE_BUSY',
])

export function maintenanceListing(page = 1) {
  return api<MaintenanceListing>(`/api/maintenance?page=${page}`)
}

export function runExport(scopes: ExportScope[], expectedRevision: number, key: string) {
  return api<{ artifact: Artifact; revision: number }>(
    '/api/maintenance/export', { scopes, expected_revision: expectedRevision }, key,
  )
}

export function runBackup(expectedRevision: number, key: string) {
  return api<{ artifact: Artifact; revision: number }>(
    '/api/maintenance/backup', { expected_revision: expectedRevision }, key,
  )
}

export function downloadArtifact(id: string) {
  return apiDownload(`/api/maintenance/artifacts/${id}`)
}

export function restorePreview(file: Blob, requestId: string, expectedRevision: number) {
  return apiUpload<RestorePreview>(
    `/api/maintenance/restore-preview?request_id=${requestId}&expected_revision=${expectedRevision}`,
    file,
  )
}

export interface RestoreConfirmBody {
  request_digest: string
  expected_revision: number
  acknowledge_replace: true
  acknowledge_history: true
}

export function restoreConfirm(operationId: string, body: RestoreConfirmBody, key: string) {
  return api<RestoreResult>(`/api/maintenance/restores/${operationId}/confirm`, body, key)
}

export function restoreStatus(operationId: string) {
  return api<RestoreStatus>(`/api/maintenance/restores/${operationId}/status`)
}

export function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

export function artifactKindLabel(kind: Artifact['kind']): string {
  return { export: '可读导出', backup: '完整备份', safety: '恢复前安全副本' }[kind]
}

export function countLabels(): string[] {
  return ['goals', 'tasks', 'records', 'fact_events', 'memories']
}

export function countLabel(table: string): string {
  return {
    goals: '目标', tasks: '任务', records: '记录', fact_events: '确认事实',
    milestones: '阶段', memories: '记忆',
  }[table] ?? table
}

export function maintenanceErrorText(cause: unknown): string {
  // 只展示后端 ApiError 自带的安全中文；浏览器层 TypeError/AbortError
  //（如 “Failed to fetch”）不直接给用户。
  if (cause instanceof ApiError && cause.message) return cause.message
  return '本地服务暂时不可用，输入已保留，可以重试同一操作。'
}
