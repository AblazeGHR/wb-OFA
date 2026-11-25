import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'

export const modelsQueryKey = ['models'] as const

export function useModels() {
  return useQuery({
    queryKey: modelsQueryKey,
    queryFn: ({ signal }) => api.listModels({}, signal),
    staleTime: 60_000,
    retry: 1,
  })
}

/** 手动刷新：refresh=true 强制后端重新探测上游。 */
export function useRefreshModels() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => api.listModels({ refresh: true }),
    onSuccess: (data) => {
      queryClient.setQueryData(modelsQueryKey, data)
    },
  })
}
