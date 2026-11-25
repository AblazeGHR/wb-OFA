import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import { isTerminalJobStatus } from '../../lib/format'

export const JOB_POLL_INTERVAL_MS = 1_000

/** `GET /api/jobs/{id}` 的轮询：到终态自动停。切号、会话复制、积分/签到共用。 */
export function useJobPolling(jobId: string | null) {
  return useQuery({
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
}
