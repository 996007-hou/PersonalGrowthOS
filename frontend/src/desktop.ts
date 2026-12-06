// The native shell supplies these only to its current main-frame loopback document.
declare global {
  interface Window {
    __PGO_DESKTOP_LAUNCH__?: string
    __PGO_DESKTOP_CLOSE__?: (sequence: number, locked: boolean, detail: string) => Promise<unknown>
  }
}

let sequence = 0

export function consumeDesktopLaunch(): string | undefined {
  const token = window.__PGO_DESKTOP_LAUNCH__
  delete window.__PGO_DESKTOP_LAUNCH__
  return typeof token === 'string' && token.length >= 32 ? token : undefined
}

/**
 * Report the close guard to the native shell (A4/U04). `detail` is a short, honest description of
 * the unfinished work ("未保存" / "待确认" wording, never claiming saved state) shown in the
 * first-close dialog so the user knows what the decision is about.
 */
export async function reportDesktopClose(locked: boolean, detail = ''): Promise<void> {
  if (!window.__PGO_DESKTOP_CLOSE__) return
  await window.__PGO_DESKTOP_CLOSE__(++sequence, locked, detail)
}
