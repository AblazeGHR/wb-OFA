import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'

/** 顶栏服务状态：10 秒轮询 /api/health（本机调用，代价可忽略）。 */
export function useServiceHealth() {
  return useQuery({
    queryKey: ['health'],
    queryFn: ({ signal }) => api.health(signal),
    refetchInterval: 10_000,
    staleTime: 5_000,
    retry: false,
  })
}
