import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import StatsPage from './StatsPage'
import { ToastProvider } from '../ui/toast'
import { ApiError, api } from '../../lib/api'
import { mockRequests, resetMock } from '../../lib/mock'

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <StatsPage />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('统计页 · 概览', () => {
  it('今日/近 7 日卡片包含请求/token/错误/分位延迟', async () => {
    renderPage()

    const today = await screen.findByTestId('stats-window-今日')
    expect(within(today).getByText('请求数')).toBeInTheDocument()
    expect(within(today).getByText('Tokens')).toBeInTheDocument()
    expect(within(today).getByText('首字 P50 / P95')).toBeInTheDocument()
    expect(within(today).getByText(/错误率/)).toBeInTheDocument()

    const week = screen.getByTestId('stats-window-近 7 日')
    expect(within(week).getByText(/基于 request_logs/)).toBeInTheDocument()
  })

  it('切换趋势窗口会按 days 重新请求', async () => {
    renderPage()
    await screen.findByTestId('stats-window-今日')

    fireEvent.click(screen.getByTestId('stats-days-7'))

    await waitFor(() => {
      const requests = mockRequests().filter((request) => request.path.startsWith('/api/stats/daily'))
      expect(requests.at(-1)?.path).toContain('days=7')
    })
  })

  it('图表按需加载后才出现', async () => {
    renderPage()

    await screen.findByTestId('stats-window-今日')
    // 图表走 React.lazy，首次渲染后才出现
    expect(await screen.findByTestId('stats-charts', {}, { timeout: 10_000 })).toBeInTheDocument()
    expect(await screen.findByTestId('trend-chart')).toBeInTheDocument()
    expect(screen.getByText('模型分布')).toBeInTheDocument()
    expect(screen.getByText('密钥分布')).toBeInTheDocument()
  })

  it('没有数据时显示空态且不渲染图表', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      gatewayKeys: [],
      gatewayLogs: [],
      gatewayUsage: [],
    })
    renderPage()

    expect(await screen.findByTestId('stats-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('stats-charts')).not.toBeInTheDocument()
  })
})

describe('统计页 · 401', () => {
  it('未授权的查询错误显示管理端 token 输入', async () => {
    vi.spyOn(api, 'statsOverview').mockRejectedValue(
      new ApiError(401, 'unauthorized', 'unauthorized'),
    )
    renderPage()

    expect(await screen.findByTestId('admin-token-prompt', {}, { timeout: 4_000 })).toBeInTheDocument()
    expect(screen.getByTestId('admin-token-input')).toHaveAttribute('type', 'password')
    expect(screen.getByText(/无法加载统计/)).toBeInTheDocument()
  })
})
