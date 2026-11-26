import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { AccountsSnapshot, CheckinStatusResponse } from '../../lib/types'

/** 账号列表是所有刷新动作后的收敛点：任何写操作都以失效这个 key 收尾。 */
export const accountsQueryKey = ['accounts'] as const
export const checkinStatusQueryKey = ['checkin-status'] as const

export function useAccounts() {
  return useQuery<AccountsSnapshot>({
    queryKey: accountsQueryKey,
    queryFn: ({ signal }) => api.listAccounts(signal),
    // 账号快照本身来自本地缓存，过期时间只影响“是否立即回源”，不影响实时性
    staleTime: 5_000,
    retry: 1,
  })
}

/**
 * 今日签到状态：`probe=true` 会实时问上游（只读），用于纠正
 * 「客户端已签到、OFA 本地没有记录」的情况。一分钟内复用结果。
 */
export function useCheckinStatus(enabled: boolean) {
  return useQuery<CheckinStatusResponse>({
    queryKey: checkinStatusQueryKey,
    queryFn: ({ signal }) => api.checkinStatus(true, signal),
    enabled,
    staleTime: 60_000,
    retry: 0,
    refetchOnWindowFocus: false,
  })
}

export function useDeleteAccount() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (accountId: string) => api.deleteAccount(accountId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: accountsQueryKey }),
  })
}
