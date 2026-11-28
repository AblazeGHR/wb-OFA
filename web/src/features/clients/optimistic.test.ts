import { QueryClient } from '@tanstack/react-query'
import { describe, expect, it } from 'vitest'
import type { ClientProbe, ClientProbeResponse, ClientsResponse } from '../../lib/types'
import { probeHasAccount } from '../accounts/ClientMarks'
import { optimisticSwitchClients, rollbackSwitchClients } from './optimistic'

function probe(target: string, accountIds: string[] = []): ClientProbe {
  return {
    target,
    installed: true,
    running: false,
    runningKnown: true,
    accountId: accountIds[0] ?? null,
    accountIds,
    version: '1.0.0',
    supported: true,
  }
}

function buildClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
}

describe('optimisticSwitchClients', () => {
  it('目标端立即变为当前账号，其它端保持不变', () => {
    const queryClient = buildClient()
    const ide = probe('ide')
    const cli = probe('cli', ['acc_old'])
    queryClient.setQueryData<ClientProbeResponse>(['clients', 'ide'], { client: ide })
    queryClient.setQueryData<ClientProbeResponse>(['clients', 'cli'], { client: cli })
    queryClient.setQueryData<ClientsResponse>(['clients'], {
      clients: [ide, cli],
      sidecar: 'ready',
      probedAt: '2026-11-27T00:00:00+08:00',
    })

    optimisticSwitchClients(queryClient, 'ide', 'acc_new')

    const ideAfter = queryClient.getQueryData<ClientProbeResponse>(['clients', 'ide'])
    expect(ideAfter?.client.accountId).toBe('acc_new')
    expect(probeHasAccount(ideAfter?.client, 'acc_new')).toBe(true)

    const cliAfter = queryClient.getQueryData<ClientProbeResponse>(['clients', 'cli'])
    expect(cliAfter?.client).toEqual(cli)

    const aggregate = queryClient.getQueryData<ClientsResponse>(['clients'])
    expect(probeHasAccount(aggregate?.clients.find((item) => item.target === 'ide'), 'acc_new')).toBe(
      true,
    )
    expect(aggregate?.clients.find((item) => item.target === 'cli')).toEqual(cli)
  })

  it('回滚恢复操作前的逐端与聚合快照', () => {
    const queryClient = buildClient()
    const ide = probe('ide')
    const aggregate: ClientsResponse = {
      clients: [ide],
      sidecar: 'ready',
      probedAt: null,
    }
    queryClient.setQueryData<ClientProbeResponse>(['clients', 'ide'], { client: ide })
    queryClient.setQueryData<ClientsResponse>(['clients'], aggregate)

    const snapshot = optimisticSwitchClients(queryClient, 'ide', 'acc_new')
    expect(
      probeHasAccount(queryClient.getQueryData<ClientProbeResponse>(['clients', 'ide'])?.client, 'acc_new'),
    ).toBe(true)

    rollbackSwitchClients(queryClient, snapshot)

    expect(queryClient.getQueryData<ClientProbeResponse>(['clients', 'ide'])).toEqual({
      client: ide,
    })
    expect(queryClient.getQueryData<ClientsResponse>(['clients'])).toEqual(aggregate)
  })

  it('target=all 时五端都写成目标账号', () => {
    const queryClient = buildClient()
    const clients = ['workbuddy', 'ide', 'cli', 'vscode', 'jetbrains'].map((target) =>
      probe(target),
    )
    queryClient.setQueryData<ClientsResponse>(['clients'], {
      clients,
      sidecar: 'ready',
      probedAt: null,
    })

    optimisticSwitchClients(queryClient, 'all', 'acc_all')

    const aggregate = queryClient.getQueryData<ClientsResponse>(['clients'])
    expect(aggregate?.clients.every((item) => probeHasAccount(item, 'acc_all'))).toBe(true)
  })
})
