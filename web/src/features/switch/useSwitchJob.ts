import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../../lib/api'
import { isTerminalJobStatus } from '../../lib/format'
import type { Job, SwitchRequest } from '../../lib/types'
import { accountsQueryKey } from '../accounts/queries'
import { clientsQueryKey } from '../clients/queries'
import {
  optimisticSwitchClients,
  rollbackSwitchClients,
  type ClientsSnapshot,
} from '../clients/optimistic'
import { describeSwitchError } from './errors'
import { useJobPolling } from '../jobs/useJobPolling'

export interface SwitchController {
  job: Job | null
  isStarting: boolean
  isRunning: boolean
  startError: string | null
  start: (payload: SwitchRequest) => void
  reset: () => void
}

/** 切号任务：202 + job 轮询；终态后失效客户端探测（当前账号会变）。 */
export function useSwitchJob(): SwitchController {
  const queryClient = useQueryClient()
  const [jobId, setJobId] = useState<string | null>(null)
  const [startError, setStartError] = useState<string | null>(null)
  const settledRef = useRef<string | null>(null)
  const snapshotRef = useRef<ClientsSnapshot | null>(null)

  const jobQuery = useJobPolling(jobId)
  const job = jobQuery.data ?? null
  const jobIdValue = job?.id ?? null
  const jobStatus = job?.status ?? null

  const mutation = useMutation({
    mutationFn: (payload: SwitchRequest) => api.switchAccount(payload),
    onMutate: (payload) => {
      snapshotRef.current = optimisticSwitchClients(
        queryClient,
        payload.target,
        payload.accountId,
      )
    },
    onSuccess: (accepted) => {
      settledRef.current = null
      setStartError(null)
      setJobId(accepted.jobId)
    },
    onError: (error) => {
      rollbackSwitchClients(queryClient, snapshotRef.current)
      snapshotRef.current = null
      setStartError(describeSwitchError(error))
    },
  })

  useEffect(() => {
    if (!jobIdValue || !jobStatus || !isTerminalJobStatus(jobStatus)) return
    if (settledRef.current === jobIdValue) return
    settledRef.current = jobIdValue
    if (jobStatus === 'done') {
      // 切号完成后立即回源一次：客户端探测 + 账号列表（图标/当前端/积分时间一起更新）
      void queryClient.invalidateQueries({ queryKey: clientsQueryKey, refetchType: 'all' })
      void queryClient.invalidateQueries({ queryKey: accountsQueryKey, refetchType: 'all' })
    } else {
      rollbackSwitchClients(queryClient, snapshotRef.current)
    }
    snapshotRef.current = null
  }, [jobIdValue, jobStatus, queryClient])

  const start = useCallback(
    (payload: SwitchRequest) => {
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
