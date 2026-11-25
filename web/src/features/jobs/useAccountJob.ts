import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, describeError } from '../../lib/api'
import { isTerminalJobStatus } from '../../lib/format'
import type { Job, JobAccepted } from '../../lib/types'
import { accountsQueryKey } from '../accounts/queries'
import { checkinLogsQueryKey } from '../tasks/queries'

export type AccountJobAction = 'credits' | 'checkin'

interface JobActionConfig {
  /** 不传 accountId 表示对全部账号执行。 */
  start: (accountId?: string) => Promise<JobAccepted>
  /** 任务终态后需要失效的缓存键。 */
  invalidates: readonly (readonly string[])[]
}

/** 两类账号任务的唯一差异集中在这里，其余（202 + job 轮询、回源）完全复用。 */
const ACTIONS: Record<AccountJobAction, JobActionConfig> = {
  credits: {
    start: (accountId) =>
      accountId ? api.refreshAccountCredits(accountId) : api.refreshAllCredits(),
    invalidates: [accountsQueryKey],
  },
  checkin: {
    start: (accountId) => (accountId ? api.checkinAccount(accountId) : api.checkinAll()),
    // 签到会写 lastCheckinAt 和任务日志，两个缓存都要回源
    invalidates: [accountsQueryKey, checkinLogsQueryKey],
  },
}

export interface AccountJobController {
  /** 已受理或进行中的任务；null 表示没在跑。 */
  job: Job | null
  isStarting: boolean
  isRunning: boolean
  /** 启动阶段（202 之前）的错误；终态错误请看 job.error。 */
  startError: string | null
  start: (accountId?: string) => void
  reset: () => void
}

const JOB_POLL_INTERVAL_MS = 1_000

/**
 * 账号任务控制器（积分刷新 / 签到）。
 *
 * 契约要求接口立即返回 `202 + jobId`，进度靠轮询 `GET /api/jobs/{id}`；
 * 到达终态后失效账号列表（签到额外失效任务日志），让页面回到最新状态。
 */
export function useAccountJob(action: AccountJobAction): AccountJobController {
  const queryClient = useQueryClient()
  const [jobId, setJobId] = useState<string | null>(null)
  const [startError, setStartError] = useState<string | null>(null)
  const settledJobRef = useRef<string | null>(null)

  const jobQuery = useQuery({
    queryKey: ['job', jobId],
    queryFn: ({ signal }) => api.getJob(jobId as string, signal),
    enabled: jobId !== null,
    refetchInterval: (query) => {
      const data = query.state.data
      return data && isTerminalJobStatus(data.status) ? false : JOB_POLL_INTERVAL_MS
    },
    retry: 2,
    staleTime: 0,
    gcTime: 60_000,
  })

  const mutation = useMutation({
    mutationFn: (accountId?: string) => ACTIONS[action].start(accountId),
    onSuccess: (accepted) => {
      settledJobRef.current = null
      setStartError(null)
      setJobId(accepted.jobId)
    },
    onError: (error) => {
      setStartError(describeError(error))
    },
  })

  const job = jobQuery.data ?? null
  const jobIdValue = job?.id ?? null
  const jobStatus = job?.status ?? null

  // 依赖原始值而不是 job 对象：即使响应对象被复用，状态变化也会触发失效
  useEffect(() => {
    if (!jobIdValue || !jobStatus || !isTerminalJobStatus(jobStatus)) return
    if (settledJobRef.current === jobIdValue) return
    settledJobRef.current = jobIdValue
    for (const queryKey of ACTIONS[action].invalidates) {
      void queryClient.invalidateQueries({ queryKey })
    }
  }, [action, jobIdValue, jobStatus, queryClient])

  const start = useCallback(
    (accountId?: string) => {
      settledJobRef.current = null
      setStartError(null)
      mutation.mutate(accountId)
    },
    [mutation],
  )

  const reset = useCallback(() => {
    settledJobRef.current = null
    setJobId(null)
    setStartError(null)
  }, [])

  const isRunning = job ? !isTerminalJobStatus(job.status) : mutation.isPending

  return { job, isStarting: mutation.isPending, isRunning, startError, start, reset }
}
