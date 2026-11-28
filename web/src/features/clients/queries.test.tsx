import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import { resetMock } from '../../lib/mock'
import { useClientProbes } from './queries'

function ProbeList() {
  const { probes } = useClientProbes()
  return <div data-testid="probe-list">{probes.map((probe) => probe.target).join(',')}</div>
}

function renderProbeList() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ProbeList />
    </QueryClientProvider>,
  )
  return queryClient
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

describe('逐端探测', () => {
  it('慢端 2s 时快端先渲染，慢端到达后补齐', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      clientLatencies: { jetbrains: 2_000 },
    })
    renderProbeList()

    await waitFor(
      () => expect(screen.getByTestId('probe-list')).toHaveTextContent('workbuddy'),
      { timeout: 1_200 },
    )
    expect(screen.getByTestId('probe-list')).not.toHaveTextContent('jetbrains')
    expect(screen.getByTestId('probe-list').textContent?.split(',')).toHaveLength(4)

    await waitFor(
      () => expect(screen.getByTestId('probe-list')).toHaveTextContent('jetbrains'),
      { timeout: 4_000 },
    )
    expect(screen.getByTestId('probe-list').textContent?.split(',')).toHaveLength(5)
  })
})
