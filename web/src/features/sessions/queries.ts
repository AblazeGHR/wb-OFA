import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../../lib/api'
import { linkQueryKey } from '../links/queries'
import { isTerminalJobStatus } from '../../lib/format'
import type { Job, SessionCopyRequest, SessionDetail, SessionsClient, SessionsResponse } from '../../lib/types'
import { useJobPolling } from '../jobs/useJobPolling'
import { describeCopyError } from '../switch/errors'

export const sessionsQueryKey = ['sessions'] as const

export function useSessions(params: { client: SessionsClient; accountId: string }) {
  return useQuery<SessionsResponse>({
    queryKey: [...sessionsQueryKey, params.client, params.accountId],
    queryFn: ({ signal }) =>
      api.listSessions({ client: params.client, accountId: params.accountId }, signal),
    enabled: params.accountId.length > 0,
    staleTime: 10_000,
    retry: 1,
  })
}

export function useSessionDetail(params: {
  client: SessionsClient
  accountId: string
  sessionId: string | null
}) {
  return useQuery<SessionDetail>({
    queryKey: ['session-detail', params.client, params.accountId, params.sessionId],
    queryFn: ({ signal }) =>
      api.getSession(params.client, params.sessionId as string, params.accountId, signal),
    enabled: params.accountId.length > 0 && Boolean(params.sessionId),
    staleTime: 10_000,
    retry: 1,
  })
}

export interface SessionCopyController {
  job: Job | null
  isStarting: boolean
  isRunning: boolean
  startError: string | null
  start: (payload: SessionCopyRequest) => void
  reset: () => void
}

/** 会话复制任务：202 + job 轮询；终态后失效会话列表。 */
export function useSessionCopyJob(): SessionCopyController {
  const queryClient = useQueryClient()
  const [jobId, setJobId] = useState<string | null>(null)
  const [startError, setStartError] = useState<string | null>(null)
  const settledRef = useRef<string | null>(null)

  const jobQuery = useJobPolling(jobId)
  const job = jobQuery.data ?? null
  const jobIdValue = job?.id ?? null
  const jobStatus = job?.status ?? null

  const mutation = useMutation({
    mutationFn: (payload: SessionCopyRequest) => api.copySessions(payload),
    onSuccess: (accepted) => {
      settledRef.current = null
      setStartError(null)
      setJobId(accepted.jobId)
    },
    onError: (error) => setStartError(describeCopyError(error)),
  })

  useEffect(() => {
    if (!jobIdValue || !jobStatus || !isTerminalJobStatus(jobStatus)) return
    if (settledRef.current === jobIdValue) return
    settledRef.current = jobIdValue
    void queryClient.invalidateQueries({ queryKey: sessionsQueryKey })
    // 复制任务可能生成关联组；刷新后会话页的复制状态徽标才会出现
    void queryClient.invalidateQueries({ queryKey: linkQueryKey })
  }, [jobIdValue, jobStatus, queryClient])

  const start = useCallback(
    (payload: SessionCopyRequest) => {
      settledRef.current = null
      setStartError(null)
      setJobId(null)
      mutation.mutate(payload)
    },
    [mutation],
  )

  const reset = useCallback(() => {
    settledRef.current = null
    setJobId(null)
    setStartError(null)
  }, [])

  const isRunning = job ? !isTerminalJobStatus(job.status) : mutation.isPending
  return { job, isStarting: mutation.isPending, isRunning, startError, start, reset }
}
