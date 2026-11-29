import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { AutostartStatus } from '../../lib/types'

export const autostartQueryKey = ['system', 'autostart'] as const

/** GET /api/system/autostart —— 当前用户级登录自启状态。 */
export function useAutostart() {
  return useQuery<AutostartStatus>({
    queryKey: autostartQueryKey,
    queryFn: ({ signal }) => api.getAutostart(signal),
    staleTime: 30_000,
    retry: 1,
  })
}

/**
 * PUT /api/system/autostart。
 *
 * 写入注册表是一次性操作，用户点完开关就期待看到结果，所以先乐观翻转，
 * 失败（422 平台不支持 / 500 注册失败）时把快照写回去——UI 保持旧值，
 * 不会出现「开关是开的但实际没写进去」的假象。
 */
export function useSetAutostart() {
  const queryClient = useQueryClient()
  return useMutation<AutostartStatus, unknown, boolean, { previous?: AutostartStatus }>({
    mutationFn: (enabled) => api.setAutostart({ enabled }),
    onMutate: async (enabled) => {
      await queryClient.cancelQueries({ queryKey: autostartQueryKey })
      const previous = queryClient.getQueryData<AutostartStatus>(autostartQueryKey)
      if (previous) {
        queryClient.setQueryData<AutostartStatus>(autostartQueryKey, { ...previous, enabled })
      }
      return { previous }
    },
    onError: (_error, _enabled, context) => {
      if (context?.previous) {
        queryClient.setQueryData(autostartQueryKey, context.previous)
      }
    },
    onSuccess: (response) => {
      queryClient.setQueryData(autostartQueryKey, response)
    },
  })
}
