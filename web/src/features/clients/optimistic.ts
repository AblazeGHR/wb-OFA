import type { QueryClient, QueryKey } from '@tanstack/react-query'
import type {
  ClientProbe,
  ClientProbeResponse,
  ClientsResponse,
  SwitchTarget,
} from '../../lib/types'
import { clientsQueryKey } from './queries'

export interface ClientsSnapshotEntry {
  queryKey: QueryKey
  data: unknown
}

export type ClientsSnapshot = ClientsSnapshotEntry[]

function isProbeResponse(data: unknown): data is ClientProbeResponse {
  return (
    typeof data === 'object' &&
    data !== null &&
    'client' in data &&
    typeof (data as ClientProbeResponse).client === 'object'
  )
}

function isClientsResponse(data: unknown): data is ClientsResponse {
  return (
    typeof data === 'object' &&
    data !== null &&
    'clients' in data &&
    Array.isArray((data as ClientsResponse).clients)
  )
}

function withAccount(probe: ClientProbe, accountId: string): ClientProbe {
  return { ...probe, accountId, accountIds: [accountId] }
}

/**
 * 切号乐观更新：把所有已缓存的客户端探测（聚合 + 逐端）改成目标账号。
 *
 * - `target === 'all'` 时五端都改；否则只改目标端；
 * - 返回操作前快照，失败时用 `rollbackSwitchClients()` 原样恢复；
 * - 只改 accountId/accountIds，不动 installed/running/version 等真实探测字段。
 */
export function optimisticSwitchClients(
  queryClient: QueryClient,
  target: SwitchTarget,
  accountId: string,
): ClientsSnapshot {
  const entries = queryClient.getQueriesData({ queryKey: clientsQueryKey })
  const snapshot: ClientsSnapshot = entries.map(([queryKey, data]) => ({
    queryKey,
    data: data === undefined ? undefined : structuredClone(data),
  }))

  for (const [queryKey, data] of entries) {
    if (isProbeResponse(data)) {
      const keyTarget = queryKey[1]
      if (target !== 'all' && keyTarget !== target) continue
      queryClient.setQueryData<ClientProbeResponse>(queryKey, {
        ...data,
        client: withAccount(data.client, accountId),
      })
      continue
    }
    if (isClientsResponse(data)) {
      queryClient.setQueryData<ClientsResponse>(queryKey, {
        ...data,
        clients: data.clients.map((probe) =>
          target === 'all' || probe.target === target ? withAccount(probe, accountId) : probe,
        ),
      })
    }
  }

  return snapshot
}

/** 恢复 `optimisticSwitchClients()` 返回的缓存快照。 */
export function rollbackSwitchClients(
  queryClient: QueryClient,
  snapshot: ClientsSnapshot | null,
): void {
  if (!snapshot) return
  for (const entry of snapshot) {
    queryClient.setQueryData(entry.queryKey, entry.data)
  }
}
