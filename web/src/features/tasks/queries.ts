import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { CheckinLogsResponse } from '../../lib/types'
import { usePageVisible } from '../../lib/usePageVisible'

/** 任务日志的查询键前缀；签完到要失效整组缓存。 */
export const checkinLogsQueryKey = ['checkin-logs'] as const

export const LOGS_REFRESH_INTERVAL_MS = 30_000
export const DEFAULT_LOG_LIMIT = 50
/** 契约允许 1..500，这里给出四档常用值。 */
export const LOG_LIMIT_OPTIONS = [50, 100, 200, 500] as const

/** 可见时 30s 自动刷新，页面隐藏时返回 false 暂停轮询。 */
export function logsRefetchInterval(visible: boolean): number | false {
  return visible ? LOGS_REFRESH_INTERVAL_MS : false
}

export interface CheckinLogFilters {
  accountId?: string
  /** 最近 N 条，契约上限 500。 */
  limit: number
}

/** 任务日志：账号筛选 + 最近 N 条（后端按 id 倒序返回）。 */
export function useCheckinLogs(filters: CheckinLogFilters) {
  const visible = usePageVisible()

  return useQuery<CheckinLogsResponse>({
    queryKey: [...checkinLogsQueryKey, filters.accountId ?? '', filters.limit],
    queryFn: ({ signal }) =>
      api.listCheckinLogs({ accountId: filters.accountId, limit: filters.limit }, signal),
    refetchInterval: logsRefetchInterval(visible),
    staleTime: 10_000,
    retry: 1,
  })
}
