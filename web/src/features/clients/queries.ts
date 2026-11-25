import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { ClientsResponse } from '../../lib/types'

export const clientsQueryKey = ['clients'] as const

/** 五端探测：sidecar 不可用时后端返回 503，错误交给页面展示。 */
export function useClients() {
  return useQuery<ClientsResponse>({
    queryKey: clientsQueryKey,
    queryFn: ({ signal }) => api.listClients(signal),
    staleTime: 5_000,
    retry: 1,
  })
}
