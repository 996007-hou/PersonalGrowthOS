// 本机草稿协议客户端（U09）：版本化保存/恢复，状态必须与最后一次修改的真实持久化一致。
// “已保存草稿”只在最新一次修改的写入被确认后出现；失败或服务中断不得用旧确认冒充新输入已保存。
import { api, ApiError } from '../api'

export type UiDraftScope = 'goal-create' | 'time-settings'
export type DraftSaveStatus = 'idle' | 'editing' | 'saving' | 'saved' | 'failed'

export interface UiDraftSnapshot<T> {
  scope: string
  version: number
  schema_version: number
  payload: T | null
  updated_at: string | null
}

export interface DraftStatusView {
  status: DraftSaveStatus
  label: string
  reason: string
  updatedAt: string | null
  hasContent: boolean
}

export const DRAFT_STATUS_LABELS: Record<DraftSaveStatus, string> = {
  idle: '',
  editing: '编辑尚未保存',
  saving: '正在保存草稿…',
  saved: '已保存草稿',
  failed: '草稿保存失败',
}

export async function sha256Hex(text: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, '0')).join('')
}

export function canonicalJson(value: unknown): string {
  const sorted = (item: unknown): unknown => Array.isArray(item) ? item.map(sorted)
    : item !== null && typeof item === 'object'
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0).map(([key, val]) => [key, sorted(val)]))
      : item
  return JSON.stringify(sorted(value))
}

export class UiDraftClient<T> {
  private version = 0
  private updatedAt: string | null = null
  private dirty = 0
  private status: DraftSaveStatus = 'idle'
  private reason = ''
  private content = false
  private pending: { request_id: string; expected_version: number; schema_version: number; payload: T | null } | null = null
  private queue: Promise<unknown> = Promise.resolve()
  private initialized = false
  private conflicted = false

  constructor(readonly scope: UiDraftScope) {}

  view(): DraftStatusView {
    return {
      status: this.status,
      label: DRAFT_STATUS_LABELS[this.status],
      reason: this.reason,
      updatedAt: this.updatedAt,
      hasContent: this.content,
    }
  }

  markEdit(): void {
    this.dirty += 1
    this.content = true
    if (this.status !== 'saving') this.status = 'editing'
    this.reason = ''
  }

  /** 读取本机草稿；失败时返回 null 并把失败原因放进状态，不静默当成“没有草稿”。 */
  async load(): Promise<UiDraftSnapshot<T> | null> {
    try {
      const snapshot = await api<UiDraftSnapshot<T>>(`/api/ui-drafts/${this.scope}`)
      this.initialized = true
      this.conflicted = false
      this.version = snapshot.version
      this.updatedAt = snapshot.updated_at
      this.content = snapshot.payload !== null
      this.status = snapshot.payload === null ? 'idle' : 'saved'
      this.reason = ''
      return snapshot
    } catch (cause) {
      this.status = 'failed'
      this.reason = cause instanceof ApiError ? cause.message : '本机草稿读取失败，未覆盖当前输入。'
      return null
    }
  }

  /**
   * 保存当前快照。payload 为 null 表示明确放弃/正式保存后的逻辑清空。
   * 仅在本次修改对应的写入被确认后才报告“已保存草稿”；同一内容在结果未知时
   * 复用同一 request_id 重试，不会因为重复写入把版本推高两次。
   */
  save(payload: T | null): Promise<boolean> {
    const stamp = this.dirty
    const frozen = JSON.parse(JSON.stringify(payload)) as T | null
    const action = this.queue.then(() => this.write(frozen, stamp))
    this.queue = action.catch(() => undefined)
    return action
  }

  private async write(payload: T | null, stamp: number): Promise<boolean> {
    if (!this.initialized || this.conflicted) {
      this.status = 'failed'
      this.reason = this.conflicted ? '另一窗口已更改草稿。当前输入保留，请先核对已保存版本，未自动覆盖。' : '尚未成功读取本机草稿，未覆盖已有内容。'
      return false
    }
    this.status = 'saving'
    try {
      // A lost response is settled using its original body/key before a later edit can write.
      const acknowledge = async () => {
        const body = this.pending!
        const snapshot = await api<UiDraftSnapshot<T>>(`/api/ui-drafts/${this.scope}`, body, body.request_id)
        this.version = snapshot.version
        this.updatedAt = snapshot.updated_at
        this.content = snapshot.payload !== null
        this.pending = null
      }
      const samePending = this.pending !== null && canonicalJson(this.pending.payload) === canonicalJson(payload)
      if (this.pending) await acknowledge()
      if (!samePending) {
        this.pending = { request_id: crypto.randomUUID(), expected_version: this.version, schema_version: 1, payload }
        await acknowledge()
      }
      if (this.dirty === stamp) {
        this.status = 'saved'
        this.reason = ''
      } else {
        // 确认的是旧修改；其后的新输入仍未持久化，不能停留/显示为已保存。
        this.status = 'editing'
      }
      return this.dirty === stamp
    } catch (cause) {
      if (cause instanceof ApiError && cause.code === 'DRAFT_VERSION_CONFLICT') {
        this.conflicted = true
        this.pending = null
      }
      this.status = 'failed'
      this.reason = cause instanceof ApiError ? cause.message : '草稿保存失败，当前输入仍保留在页面上。'
      return false
    }
  }
}
