import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import TokenStatsPage from './TokenStatsPage'
import { ToastProvider } from '../ui/toast'
import { mockRequests, resetMock } from '../../lib/mock'

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <TokenStatsPage />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

describe('Token 统计页 · 状态与概览', () => {
  it('展示扫描状态、来源与总量指标', async () => {
    renderPage()

    const status = await screen.findByTestId('token-status')
    expect(within(status).getByText('CodeBuddy CLI')).toBeInTheDocument()
    expect(within(status).getAllByText(/文件/).length).toBeGreaterThan(0)

    expect(await screen.findByText('总 tokens')).toBeInTheDocument()
    expect(screen.getByText('缓存命中率')).toBeInTheDocument()
    expect(screen.queryByTestId('token-empty')).not.toBeInTheDocument()

    const sessionsTable = await screen.findByTestId('token-sessions')
    expect(within(sessionsTable).getByText(/最近 24 条|最近 50 条/)).toBeInTheDocument()
  })

  it('切换窗口会按 days 重新请求', async () => {
    renderPage()
    await screen.findByTestId('token-status')

    fireEvent.click(screen.getByTestId('token-days-7'))

    await waitFor(() => {
      const requests = mockRequests().filter((request) =>
        request.path.startsWith('/api/token-stats/daily'),
      )
      expect(requests.at(-1)?.path).toContain('days=7')
    })
  })

  it('重新扫描：202 + job 进度，完成后自动回源', async () => {
    renderPage()
    await screen.findByTestId('token-status')

    fireEvent.click(screen.getByTestId('token-refresh'))

    expect(await screen.findByTestId('token-scan-job')).toBeInTheDocument()
    const posts = mockRequests().filter(
      (request) => request.method === 'POST' && request.path === '/api/token-stats/refresh',
    )
    expect(posts).toHaveLength(1)

    await waitFor(
      () => {
        const job = screen.getByTestId('token-scan-job')
        expect(job.textContent).toContain('扫描完成')
      },
      { timeout: 12_000 },
    )
  })

  it('空数据展示空态', async () => {
    resetMock({ enabled: true, latencyMs: 0, tokenStats: { empty: true } })
    renderPage()

    expect(await screen.findByTestId('token-empty')).toBeInTheDocument()
  })

  it('扫描中禁用重新扫描并显示扫描徽标', async () => {
    resetMock({ enabled: true, latencyMs: 0, tokenStats: { scanning: true } })
    renderPage()
    await screen.findByTestId('token-status')

    expect(screen.getByText('扫描中')).toBeInTheDocument()
    expect(screen.getByTestId('token-refresh')).toBeDisabled()
  })
})
