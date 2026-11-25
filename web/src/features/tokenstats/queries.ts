import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'

export const tokenStatsQueryKey = ['token-stats'] as const

export function useTokenStatsStatus() {
  return useQuery({
    queryKey: [...tokenStatsQueryKey, 'status'],
    queryFn: ({ signal }) => api.tokenStatsStatus(signal),
    staleTime: 15_000,
    retry: 1,
  })
}

export function useTokenStatsOverview(days: number) {
  return useQuery({
    queryKey: [...tokenStatsQueryKey, 'overview', days],
    queryFn: ({ signal }) => api.tokenStatsOverview(days, signal),
    staleTime: 30_000,
    retry: 1,
  })
}

export function useTokenStatsDaily(days: number) {
  return useQuery({
    queryKey: [...tokenStatsQueryKey, 'daily', days],
    queryFn: ({ signal }) => api.tokenStatsDaily(days, signal),
    staleTime: 30_000,
    retry: 1,
  })
}

export function useTokenStatsSessions() {
  return useQuery({
    queryKey: [...tokenStatsQueryKey, 'sessions'],
    queryFn: ({ signal }) => api.tokenStatsSessions(50, signal),
    staleTime: 30_000,
    retry: 1,
  })
}

export function useTokenStatsProjects() {
  return useQuery({
    queryKey: [...tokenStatsQueryKey, 'projects'],
    queryFn: ({ signal }) => api.tokenStatsProjects(20, signal),
    staleTime: 30_000,
    retry: 1,
  })
}

export function useInvalidateTokenStats() {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries({ queryKey: tokenStatsQueryKey })
}

/** 触发扫描：202 + job，进度/完成后由页面轮询并失效缓存。 */
export function useRefreshTokenStats() {
  return useMutation({
    mutationFn: () => api.tokenStatsRefresh(),
  })
}
