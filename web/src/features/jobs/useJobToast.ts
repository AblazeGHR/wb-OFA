import { useEffect, useRef } from 'react'
import { useToast } from '../../app/ui/toast'
import { formatJobProgress, isTerminalJobStatus, jobErrorMessage } from '../../lib/format'
import type { Job } from '../../lib/types'

/**
 * 任务终态提示：同一个 jobId 只提示一次。
 *
 * 依赖 ID/状态的原始值而不是 job 对象，避免响应对象被复用时漏掉终态。
 */
export function useJobToast(job: Job | null, doneLabel: string): void {
  const toast = useToast()
  const toastedRef = useRef<string | null>(null)

  const jobId = job?.id ?? null
  const status = job?.status ?? null
  const progress = job ? formatJobProgress(job) : ''
  const failure = job ? jobErrorMessage(job) : ''

  useEffect(() => {
    if (!jobId || !status || !isTerminalJobStatus(status)) return
    if (toastedRef.current === jobId) return
    toastedRef.current = jobId
    if (status === 'done') toast.push(`${doneLabel}（${progress}）`, 'success')
    else if (status === 'error') toast.push(failure, 'error')
  }, [jobId, status, progress, failure, doneLabel, toast])
}

/** 启动阶段的错误（202 之前被拒）统一提示一次。 */
export function useStartErrorToast(error: string | null): void {
  const toast = useToast()
  useEffect(() => {
    if (error) toast.push(error, 'error')
  }, [error, toast])
}
