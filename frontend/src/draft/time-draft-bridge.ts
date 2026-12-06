// B 组 TimeDraftSnapshot 的兼容接点与安全 fallback（A 组不实现时间组件本身）。
// 时间组件的完整草稿接入由根组合验收；在 B 组 TimeSettings 暴露三个接口之前，
// 这里如实返回“未接入/不可持久化”，绝不谎称时间草稿已保存到本机。
import type { TimeDraftSnapshot } from '../time-draft'
export type { TimeDraftSnapshot } from '../time-draft'

export interface TimeDraftRestoreResult {
  status: 'restored' | 'needs_review' | 'rejected'
  message?: string
}

export interface TimeLeaveState {
  kind: 'clean' | 'dirty' | 'preview' | 'busy' | 'unknown'
  reason: string
  canPersist: boolean
}

export interface TimeDraftPort {
  /** B 组接口是否已接入本树。false 时不得声称时间草稿已落盘。 */
  available: boolean
  exportDraft(): TimeDraftSnapshot | null
  restoreDraft(snapshot: TimeDraftSnapshot): Promise<TimeDraftRestoreResult>
  getLeaveState(): TimeLeaveState
}

export interface TimeDraftComponent {
  exportDraft?: () => TimeDraftSnapshot | null
  restoreDraft?: (snapshot: TimeDraftSnapshot) => Promise<TimeDraftRestoreResult>
  getLeaveState?: () => TimeLeaveState
}

export const TIME_DRAFT_UNAVAILABLE: TimeLeaveState = {
  kind: 'unknown',
  reason: '时间设置草稿接口尚未接入（等待 B 组 TimeSettings 提供 exportDraft/restoreDraft/getLeaveState）；本机未保存时间草稿。',
  canPersist: false,
}

export function timeDraftPort(component: unknown): TimeDraftPort {
  const candidate = (component ?? null) as TimeDraftComponent | null
  const ready = !!candidate
    && typeof candidate.exportDraft === 'function'
    && typeof candidate.restoreDraft === 'function'
    && typeof candidate.getLeaveState === 'function'
  if (!ready) {
    return {
      available: false,
      exportDraft: () => null,
      restoreDraft: async () => ({ status: 'rejected', message: TIME_DRAFT_UNAVAILABLE.reason }),
      getLeaveState: () => TIME_DRAFT_UNAVAILABLE,
    }
  }
  return {
    available: true,
    exportDraft: () => candidate.exportDraft!(),
    restoreDraft: snapshot => candidate.restoreDraft!(snapshot),
    getLeaveState: () => candidate.getLeaveState!(),
  }
}
