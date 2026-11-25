import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, describeError } from '../../lib/api'
import { isTerminalJobStatus } from '../../lib/format'
import type { Job } from '../../lib/types'
import { accountsQueryKey } from './queries'

export interface CreditRefreshController {
  /** 已受理或进行中的任务；null 表示没在跑。 */
  job: Job | null
  isStarting: boolean
  isRunning: boolean
  /** 启动阶段（202 之前）的错误；终态错误请看 job.error。 */
  startError: string | null
  /** 不传 accountId 表示刷新全部账号。 */
  start: (accountId?: string) => void
  reset: () => void
}

const JOB_POLL_INTERVAL_MS = 1_000

/**
 * 积分刷新任务控制器。
 *
 * 契约要求接口立即返回 `202 + jobId`，进度由轮询 `GET /api/jobs/{id}` 获取，
 * 完成后失效账号列表，让卡片上的“数据时间”回到“刚刚”。
 */
export function useCreditRefreshJob(): CreditRefreshController {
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
    mutationFn: (accountId?: string) =>
      accountId ? api.refreshAccountCredits(accountId) : api.refreshAllCredits(),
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
    void queryClient.invalidateQueries({ queryKey: accountsQueryKey })
  }, [jobIdValue, jobStatus, queryClient])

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

  return {
    job,
    isStarting: mutation.isPending,
    isRunning,
    startError,
    start,
    reset,
  }
}
