import { useQueries, useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { ClientProbe, ClientProbeResponse, ClientTarget, ClientsResponse } from '../../lib/types'
import { CLIENT_TARGETS } from './presentation'

/** 前缀 key：聚合 `/api/clients` 与逐端 `/api/clients/{target}` 都以它为前缀。 */
export const clientsQueryKey = ['clients'] as const

export function clientProbeQueryKey(target: ClientTarget) {
  return ['clients', target] as const
}

/** 五端聚合探测（本机页用；保留聚合接口不动）。 */
export function useClients() {
  return useQuery<ClientsResponse>({
    queryKey: clientsQueryKey,
    queryFn: ({ signal }) => api.listClients(signal),
    staleTime: 5_000,
    retry: 1,
  })
}

function clientProbeOptions(target: ClientTarget) {
  return {
    queryKey: clientProbeQueryKey(target),
    queryFn: ({ signal }: { signal: AbortSignal }) => api.getClientProbe(target, signal),
    staleTime: 5_000,
    retry: 1,
  }
}

/** 单端探测：慢端不影响快端。 */
export function useClientProbe(target: ClientTarget) {
  return useQuery<ClientProbeResponse>(clientProbeOptions(target))
}

export interface ClientProbesResult {
  /** 已返回的端，按 CLIENT_TARGETS 顺序合并；未返回的端不伪造占位。 */
  probes: ClientProbe[]
  /** 五端各自的查询状态，按 CLIENT_TARGETS 顺序。 */
  results: Array<{ data?: ClientProbeResponse; isPending: boolean; isError: boolean }>
}

/** 首屏逐端并行探测：某端先返回就先亮，慢端不阻塞其余端。 */
export function useClientProbes(): ClientProbesResult {
  const results = useQueries({
    queries: CLIENT_TARGETS.map((target) => clientProbeOptions(target)),
  })

  const probes = results.flatMap((result) => (result.data ? [result.data.client] : []))

  return {
    probes,
    results: results.map((result) => ({
      data: result.data,
      isPending: result.isPending,
      isError: result.isError,
    })),
  }
}
