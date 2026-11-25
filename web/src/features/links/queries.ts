import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { LinkSyncRequest } from '../../lib/types'

export const linkQueryKey = ['session-links'] as const

export function useSessionLinks(client: string) {
  return useQuery({
    queryKey: [...linkQueryKey, client],
    queryFn: ({ signal }) => api.listSessionLinks(client || undefined, signal),
    staleTime: 15_000,
    retry: 1,
  })
}

export function useSyncSessionLink() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (params: { id: string; payload: LinkSyncRequest }) =>
      api.syncSessionLink(params.id, params.payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: linkQueryKey })
    },
  })
}

export function useDeleteSessionLink() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.deleteSessionLink(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: linkQueryKey })
    },
  })
}
