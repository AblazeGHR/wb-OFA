/** `/api/rotate/*` 的 mock：状态 + 手动轮换（job 由主 mock 的 job 层创建）。 */
import type { AutoRotateSettings, RotateStatus } from './types'

export interface RotateMockState {
  lastRunAt: string | null
  lastResult: Record<string, unknown> | null
  runs: number
}

export function createRotateMockState(): RotateMockState {
  return { lastRunAt: null, lastResult: null, runs: 0 }
}

export function rotateStatusPayload(
  state: RotateMockState,
  autoRotate: AutoRotateSettings | undefined,
): RotateStatus {
  const enabled = autoRotate?.enabled ?? false
  const interval = autoRotate?.intervalMinutes ?? 30
  const strategy = autoRotate?.strategy ?? 'soonest'
  return {
    enabled,
    strategy,
    lastRunAt: state.lastRunAt,
    lastResult: state.lastResult,
    nextRunAt: enabled ? new Date(Date.now() + interval * 60_000).toISOString() : null,
  }
}

/** 轮换 job 完成：记录时间与结果摘要。 */
export function markRotateDone(state: RotateMockState): void {
  state.runs += 1
  state.lastRunAt = new Date().toISOString()
  state.lastResult = {
    ok: true,
    switched: 1,
    skipped: 0,
    reason: 'done',
    jobId: `job_rotate_mock_${state.runs}`,
  }
}
