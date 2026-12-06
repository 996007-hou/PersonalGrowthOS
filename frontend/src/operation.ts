// Operation status for the current action area (U13): what is running, why it
// failed, and which concrete action comes next. Pure logic lives here so it can
// be checked without a browser; the Vue surface only renders this view model.
import { ApiError, isUnknownOutcome } from './api'

export type OperationPhase = 'idle' | 'running' | 'failed' | 'unknown'
export type OperationActionId = 'cancel-wait' | 'retry' | 'recheck' | 'edit-input' | 'reload-service' | 'dismiss'

export interface OperationAction { id: OperationActionId; label: string }
export interface OperationView {
  phase: OperationPhase
  /** Short heading shown next to the action button: 处理中 / 未能完成 / 结果未知. */
  title: string
  /** Human-readable reason in Chinese, always explains what happened. */
  reason: string
  code: string
  /** The local service may still apply or have applied the request. */
  unknownOutcome: boolean
  actions: OperationAction[]
}

export const IDLE_OPERATION: OperationView = {
  phase: 'idle', title: '', reason: '', code: '', unknownOutcome: false, actions: [],
}

export function runningOperation(action: string): OperationView {
  return {
    phase: 'running',
    title: '处理中',
    reason: `${action}正在本机处理。可以停止等待；停止等待不代表本机服务已取消。`,
    code: '',
    unknownOutcome: false,
    actions: [{ id: 'cancel-wait', label: '停止等待' }],
  }
}

export interface OperationLabels { retry?: string; edit?: string }

/** Map a thrown cause onto the operation view shown in the current action area. */
export function failedOperation(action: string, cause: unknown, labels: OperationLabels = {}): OperationView {
  const code = cause instanceof ApiError ? cause.code : (cause instanceof Error ? 'LOCAL_ERROR' : 'UNKNOWN')
  const raw = cause instanceof Error ? cause.message : '发生了未知问题。'
  const unknown = isUnknownOutcome(cause)
  const retryLabel = labels.retry ?? '重试'
  const editLabel = labels.edit ?? '返回修改'
  if (unknown) {
    return {
      phase: 'unknown',
      title: '结果未知',
      reason: `${action}已发出请求，但没有收到确认结果：${raw} 本机服务可能已经处理完这次请求。请用同一请求身份核对，不要直接重复创建。`,
      code,
      unknownOutcome: true,
      actions: [
        { id: 'recheck', label: '核对这次结果' },
        { id: 'edit-input', label: '修改输入（保留本次核对）' },
      ],
    }
  }
  const local = code === 'LOCAL_INPUT' || code === 'LOCAL_ERROR'
  return {
    phase: 'failed',
    title: '未能完成',
    reason: local ? `${action}没有发出请求：${raw}` : `${action}未能完成：${raw}`,
    code,
    unknownOutcome: false,
    actions: [
      { id: 'retry', label: retryLabel },
      { id: 'edit-input', label: editLabel },
      ...(code === 'SERVICE_UNREACHABLE' || code === 'SERVICE_UNREADABLE' || code === 'SERVICE_UNAVAILABLE'
        ? [{ id: 'reload-service' as const, label: '重试连接本地服务' }] : []),
    ],
  }
}

/** True while the page must keep the close guard and the leave flow informed. */
export function operationKeepsGuard(view: OperationView): boolean {
  return view.phase === 'running' || view.phase === 'unknown'
}
