import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type {
  GatewayProtocol,
  GatewaySettings,
  GatewaySettingsPatch,
  KeyCreateRequest,
  KeyUpdateRequest,
  LogsResponse,
} from '../../lib/types'

export const keysQueryKey = ['gateway', 'keys'] as const
export const logsQueryKey = ['gateway', 'logs'] as const
export const gatewaySettingsQueryKey = ['gateway', 'settings'] as const
export const statsQueryKey = ['gateway', 'stats'] as const

export function useKeys() {
  return useQuery({
    queryKey: keysQueryKey,
    queryFn: ({ signal }) => api.listKeys({ limit: 200 }, signal),
    staleTime: 10_000,
    retry: 1,
  })
}

export function useKeyUsage(keyId: string | null, days = 30) {
  return useQuery({
    queryKey: ['gateway', 'key-usage', keyId, days],
    queryFn: ({ signal }) => api.getKeyUsage(keyId as string, days, signal),
    enabled: Boolean(keyId),
    staleTime: 10_000,
    retry: 1,
  })
}

function useInvalidateKeys() {
  const queryClient = useQueryClient()
  return () => {
    void queryClient.invalidateQueries({ queryKey: keysQueryKey })
    void queryClient.invalidateQueries({ queryKey: statsQueryKey })
  }
}

export function useCreateKey() {
  const invalidate = useInvalidateKeys()
  return useMutation({
    mutationFn: (payload: KeyCreateRequest) => api.createKey(payload),
    onSuccess: invalidate,
  })
}

export function useUpdateKey() {
  const invalidate = useInvalidateKeys()
  return useMutation({
    mutationFn: (params: { id: string; patch: KeyUpdateRequest }) =>
      api.patchKey(params.id, params.patch),
    onSuccess: invalidate,
  })
}

export function useDeleteKey() {
  const invalidate = useInvalidateKeys()
  return useMutation({
    mutationFn: (id: string) => api.deleteKey(id),
    onSuccess: invalidate,
  })
}

export function useRotateKey() {
  const invalidate = useInvalidateKeys()
  return useMutation({
    mutationFn: (id: string) => api.rotateKey(id),
    onSuccess: invalidate,
  })
}

export interface LogFilters {
  keyId?: string
  model?: string
  status?: string
  protocol?: GatewayProtocol | ''
}

export const LOGS_PAGE_SIZE = 50

/** 日志：keyset 分页（cursor 为上一页最后一条 id），筛选变化就从第一页重来。 */
export function useLogs(filters: LogFilters) {
  return useInfiniteQuery<LogsResponse>({
    queryKey: [...logsQueryKey, filters.keyId ?? '', filters.model ?? '', filters.status ?? '', filters.protocol ?? ''],
    queryFn: ({ pageParam, signal }) =>
      api.listLogs(
        {
          limit: LOGS_PAGE_SIZE,
          cursor: typeof pageParam === 'string' ? pageParam : undefined,
          keyId: filters.keyId,
          model: filters.model,
          status: filters.status,
          protocol: filters.protocol,
        },
        signal,
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.nextCursor ?? undefined,
    staleTime: 10_000,
    retry: 1,
  })
}

export function useStatsOverview() {
  return useQuery({
    queryKey: [...statsQueryKey, 'overview'],
    queryFn: ({ signal }) => api.statsOverview(signal),
    staleTime: 30_000,
    retry: 1,
  })
}

export function useStatsDaily(days: number) {
  return useQuery({
    queryKey: [...statsQueryKey, 'daily', days],
    queryFn: ({ signal }) => api.statsDaily(days, signal),
    staleTime: 30_000,
    retry: 1,
  })
}

export function useStatsModels() {
  return useQuery({
    queryKey: [...statsQueryKey, 'models'],
    queryFn: ({ signal }) => api.statsModels(signal),
    staleTime: 30_000,
    retry: 1,
  })
}

export function useStatsKeys() {
  return useQuery({
    queryKey: [...statsQueryKey, 'keys'],
    queryFn: ({ signal }) => api.statsKeys(signal),
    staleTime: 30_000,
    retry: 1,
  })
}

export function useGatewaySettings() {
  return useQuery<GatewaySettings>({
    queryKey: gatewaySettingsQueryKey,
    queryFn: ({ signal }) => api.getGatewaySettings(signal),
    staleTime: 30_000,
    retry: 1,
  })
}

export function useSaveGatewaySettings() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (patch: GatewaySettingsPatch) => api.updateGatewaySettings(patch),
    onSuccess: (response) => {
      queryClient.setQueryData(gatewaySettingsQueryKey, response)
    },
  })
}
