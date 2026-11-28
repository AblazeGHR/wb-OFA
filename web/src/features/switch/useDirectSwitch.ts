import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useToast } from '../../app/ui/toast'
import { api, describeError } from '../../lib/api'
import { isTerminalJobStatus } from '../../lib/format'
import type { ClientTarget, Job, SwitchRequest } from '../../lib/types'
import { accountsQueryKey } from '../accounts/queries'
import { clientsQueryKey } from '../clients/queries'
import {
  optimisticSwitchClients,
  rollbackSwitchClients,
  type ClientsSnapshot,
} from '../clients/optimistic'
import { useJobPolling } from '../jobs/useJobPolling'
import { describeSwitchError, describeSwitchJobError } from './errors'

export interface PendingSwitch {
  accountId: string
  target: ClientTarget
}

/** 任务结果里 sidecar 的 restartRequired（兼容直接放在顶层）。 */
function restartRequired(job: Job): boolean {
  const result = job.result ?? {}
  if (result.restartRequired === true) return true
  const sidecar = result.sidecar as Record<string, unknown> | undefined
  const inner = sidecar?.result as Record<string, unknown> | undefined
  return inner?.restartRequired === true
}

/**
 * 卡片头像图标上的“直连切号”：POST /api/switch + job 轮询。
 *
 * - POST 开始即进入 busy，所有图标禁用，只有目标端显示 spinner；
 * - 终态后失效 clients/accounts（当前账号高亮与积分都会变化）；
 * - 409/503/超时沿用 SwitchDialog 的文案；CLI 返回 restartRequired 时提示重启会话。
 */
export function useDirectSwitch() {
  const queryClient = useQueryClient()
  const toast = useToast()
  const [jobId, setJobId] = useState<string | null>(null)
  const [pending, setPending] = useState<PendingSwitch | null>(null)
  const settledRef = useRef<string | null>(null)
  const snapshotRef = useRef<ClientsSnapshot | null>(null)

  const jobQuery = useJobPolling(jobId)
  const job = jobQuery.data ?? null
  const jobError = jobQuery.error

  const mutation = useMutation({
    mutationFn: (payload: SwitchRequest) => api.switchAccount(payload),
    onMutate: (payload) => {
      settledRef.current = null
      snapshotRef.current = optimisticSwitchClients(
        queryClient,
        payload.target,
        payload.accountId,
      )
      setPending({ accountId: payload.accountId, target: payload.target as ClientTarget })
    },
    onSuccess: (accepted) => setJobId(accepted.jobId),
    onError: (error) => {
      rollbackSwitchClients(queryClient, snapshotRef.current)
      snapshotRef.current = null
      setPending(null)
      setJobId(null)
      toast.push(describeSwitchError(error), 'error')
    },
  })

  useEffect(() => {
    if (!job || !pending || !isTerminalJobStatus(job.status)) return
    if (settledRef.current === job.id) return
    settledRef.current = job.id

    if (job.status === 'done') {
      void queryClient.invalidateQueries({ queryKey: clientsQueryKey, refetchType: 'all' })
      void queryClient.invalidateQueries({ queryKey: accountsQueryKey, refetchType: 'all' })
      const restart = restartRequired(job)
      toast.push(
        restart
          ? '切号完成，但 CodeBuddy CLI 正在运行：请重启 CLI 会话后新账号才生效'
          : '切号完成',
        restart ? 'info' : 'success',
      )
    } else {
      rollbackSwitchClients(queryClient, snapshotRef.current)
      toast.push(describeSwitchJobError(job), 'error')
    }
    snapshotRef.current = null
    setPending(null)
    setJobId(null)
  }, [job, pending, queryClient, toast])

  // 轮询本身失败（重试后仍无数据）：清掉 busy，避免图标一直转圈
  useEffect(() => {
    if (!jobError || !pending) return
    rollbackSwitchClients(queryClient, snapshotRef.current)
    snapshotRef.current = null
    setPending(null)
    setJobId(null)
    toast.push(`切号状态获取失败：${describeError(jobError)}`, 'error')
  }, [jobError, pending, queryClient, toast])

  const start = useCallback(
    (accountId: string, target: ClientTarget) => {
      if (mutation.isPending || jobId) return
      mutation.mutate({ target, accountId, options: { restart: true } })
    },
    [jobId, mutation],
  )

  return {
    start,
    pending,
    job,
    busy: mutation.isPending || jobId !== null,
  }
}
