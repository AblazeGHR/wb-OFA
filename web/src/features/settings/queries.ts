import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { Settings, SettingsPatch } from '../../lib/types'

export const settingsQueryKey = ['settings'] as const

export function useSettings() {
  return useQuery<Settings>({
    queryKey: settingsQueryKey,
    queryFn: ({ signal }) => api.getSettings(signal),
    staleTime: 30_000,
    retry: 1,
  })
}

/** 保存成功后直接把服务端返回的完整配置写回缓存，避免多一次往返。 */
export function useSaveSettings() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (patch: SettingsPatch) => api.updateSettings(patch),
    onSuccess: (response) => {
      queryClient.setQueryData(settingsQueryKey, response)
    },
  })
}
