import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../../lib/api'
import { isTerminalJobStatus } from '../../lib/format'
import { useJobPolling } from '../jobs/useJobPolling'
import { settingsQueryKey } from '../settings/queries'

export const rotateStatusQueryKey = ['rotate-status'] as const

export function useRotateStatus() {
  return useQuery({
    queryKey: rotateStatusQueryKey,
    queryFn: ({ signal }) => api.rotateStatus(signal),
    staleTime: 15_000,
    retry: 1,
  })
}

/** 立即轮换：202 + job 轮询；完成后失效状态与设置（调度会重排 nextRunAt）。 */
export function useRotateNow() {
  const queryClient = useQueryClient()
  const [jobId, setJobId] = useState<string | null>(null)
  const settledRef = useRef<string | null>(null)

  const jobQuery = useJobPolling(jobId)
  const job = jobQuery.data ?? null
  const jobIdValue = job?.id ?? null
  const jobStatus = job?.status ?? null

  const mutation = useMutation({ mutationFn: () => api.rotateRunNow() })

  useEffect(() => {
    if (!jobIdValue || !jobStatus || !isTerminalJobStatus(jobStatus)) return
    if (settledRef.current === jobIdValue) return
    settledRef.current = jobIdValue
    void queryClient.invalidateQueries({ queryKey: rotateStatusQueryKey })
    void queryClient.invalidateQueries({ queryKey: settingsQueryKey })
  }, [jobIdValue, jobStatus, queryClient])

  const start = useCallback(() => {
    settledRef.current = null
    setJobId(null)
    mutation.mutate(undefined, {
      onSuccess: (accepted) => setJobId(accepted.jobId),
    })
  }, [mutation])

  const isRunning = job ? !isTerminalJobStatus(job.status) : mutation.isPending
  return { job, isStarting: mutation.isPending, isRunning, startError: mutation.error, start }
}
