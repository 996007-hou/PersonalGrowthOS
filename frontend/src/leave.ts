// 导航离开流程（U07）：草稿可保留后切换，或明确继续编辑/放弃；待确认预览有固定说明与处理入口。
// 纯逻辑放这里以便窄检查；不在这里做任何业务写入——放弃预览等破坏性动作仍走原有显式确认。
export type DraftLikeStatus = 'idle' | 'editing' | 'saving' | 'saved' | 'failed'

export interface ChildBlocker {
  /** 所属编辑会话：时间/记录/里程碑/历史/恢复/AI 设置等仍在编辑中的输入。 */
  source: string
  reason: string
  /** 返回该会话继续编辑的视图标识。 */
  view: string
}

export interface LeaveContext {
  busy: boolean
  operationUnknown: boolean
  draftStatus: DraftLikeStatus
  draftHasContent: boolean
  hasPendingProposal: boolean
  childBlocker: ChildBlocker | null
  /** 当前这份时间输入是否能持久化；预览不能按普通草稿保存。 */
  timeDraftPersistable: boolean
  childViewActive?: boolean
}

export interface LeaveChoice {
  id: 'stay' | 'keep-draft' | 'discard-draft' | 'stop-wait-and-switch' | 'check-result'
    | 'keep-time-draft' | 'keep-and-switch' | 'handle-preview' | 'discard-preview' | 'handle-child'
  label: string
  kind: 'primary' | 'safe' | 'destructive'
}

export interface LeaveBanner {
  title: string
  reason: string
  actions: { id: string; label: string }[]
}

export interface LeavePlan {
  /** 无任何未决状态时为 true：直接切换，不打扰用户。 */
  canSwitchNow: boolean
  blockers: { title: string; reason: string }[]
  choices: LeaveChoice[]
  banner: LeaveBanner | null
}

const STAY: LeaveChoice = { id: 'stay', label: '继续编辑', kind: 'safe' }

export function planLeave(context: LeaveContext): LeavePlan {
  // 1) 其它组件的编辑会话：不能借导航绕过，但必须解释并给出返回入口。
  if (context.childBlocker) {
    const blocker = context.childBlocker
    const reason = blocker.reason
    const stay: LeaveChoice = { ...STAY, label: context.childViewActive ? '返回继续编辑' : '留在当前页面' }
    return {
      canSwitchNow: false,
      blockers: [{ title: `${blocker.source}还在编辑`, reason }],
      choices: [
        ...(context.timeDraftPersistable && blocker.source === '时间与课表' ? [{ id: 'keep-time-draft' as const, label: '保存时间草稿并切换', kind: 'primary' as const }] : []),
        ...(!context.childViewActive ? [{ id: 'handle-child' as const, label: `返回${blocker.source}`, kind: 'primary' as const }] : []),
        stay,
      ],
      banner: {
        title: `${blocker.source}有未完成的编辑`,
        reason,
        actions: context.childViewActive ? [] : [{ id: 'handle-child', label: `返回${blocker.source}` }],
      },
    }
  }
  // 2) 请求在途：只有“继续等待”和“停止等待并切换（结果未知，保留核对）”两条安全路径。
  if (context.busy) {
    return {
      canSwitchNow: false,
      blockers: [{ title: '本机请求正在进行', reason: '停止等待不代表服务已取消，结果需要核对。' }],
      choices: [
        { id: 'stay', label: '继续等待', kind: 'primary' },
        { id: 'stop-wait-and-switch', label: '停止等待并切换（结果未知）', kind: 'safe' },
      ],
      banner: {
        title: '本机请求正在进行',
        reason: '停止等待不代表服务已取消，结果需要核对。',
        actions: [{ id: 'stay', label: '继续等待' }],
      },
    }
  }
  // 3) 结果未知：必须保留核对入口，不能当作业已完成或已丢失。
  if (context.operationUnknown) {
    return {
      canSwitchNow: false,
      blockers: [{ title: '有一次结果未知的操作', reason: '需要按同一请求身份核对结果，避免重复创建。' }],
      choices: [
        { id: 'check-result', label: '核对这次结果', kind: 'primary' },
        { id: 'keep-and-switch', label: '保留待核对状态并切换', kind: 'safe' },
        STAY,
      ],
      banner: {
        title: '有一次结果未知的操作',
        reason: '可按同一请求身份核对结果；核对前不要重复创建。',
        actions: [{ id: 'check-result', label: '核对这次结果' }],
      },
    }
  }
  // 4) 目标草稿：保留后切换 / 继续编辑 / 明确放弃。
  if (context.draftStatus === 'editing' || context.draftStatus === 'failed' || context.draftStatus === 'saving') {
    const reason = context.draftStatus === 'saving'
      ? '草稿正在写入本机。'
      : context.draftStatus === 'failed'
        ? '草稿尚未成功保存到本机，离开前请先保存或明确放弃。'
        : '有尚未保存到本机草稿的修改。'
    return {
      canSwitchNow: false,
      blockers: [{ title: '目标草稿未保存', reason }],
      choices: [
        { id: 'keep-draft', label: '保存草稿并切换', kind: 'primary' },
        STAY,
        { id: 'discard-draft', label: '放弃草稿并切换', kind: 'destructive' },
      ],
      banner: {
        title: '目标草稿未保存',
        reason,
        actions: [
          { id: 'keep-draft', label: '保存草稿并切换' },
          { id: 'discard-draft', label: '放弃草稿' },
        ],
      },
    }
  }
  // 5) 待确认预览：固定说明原因并提供处理入口，不再整片禁用导航。
  if (context.hasPendingProposal) {
    return {
      canSwitchNow: false,
      blockers: [{
        title: '有 1 份计划预览等待确认',
        reason: '预览尚未确认保存或放弃；切换后仍可回来处理，也可以明确放弃。',
      }],
      choices: [
        { id: 'handle-preview', label: '去处理预览', kind: 'primary' },
        { id: 'keep-and-switch', label: '保留预览并切换', kind: 'safe' },
        { id: 'discard-preview', label: '放弃预览并切换', kind: 'destructive' },
      ],
      banner: {
        title: '有 1 份计划预览等待确认',
        reason: '预览尚未确认保存或放弃；切换后仍可回来处理，也可以明确放弃。',
        actions: [
          { id: 'handle-preview', label: '去处理预览' },
          { id: 'discard-preview', label: '放弃预览' },
        ],
      },
    }
  }
  // 6) 已保存草稿或干净：直接切换；草稿保留在本机，可随时恢复。
  return {
    canSwitchNow: true,
    blockers: [],
    choices: [],
    banner: context.draftStatus === 'saved' && context.draftHasContent
      ? {
        title: '目标草稿已保存在本机',
        reason: '切换不会丢掉草稿；回到新建目标时会自动恢复。',
        actions: [],
      }
      : null,
  }
}
