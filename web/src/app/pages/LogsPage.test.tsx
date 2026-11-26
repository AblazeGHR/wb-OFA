import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LogsPage from './LogsPage'
import { ToastProvider } from '../ui/toast'
import { ApiError, api } from '../../lib/api'
import { mockRequests, resetMock } from '../../lib/mock'
import type { RequestLogEntry } from '../../lib/types'

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <LogsPage />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

function makeLogs(count: number): RequestLogEntry[] {
  return Array.from({ length: count }, (_, index) => ({
    id: count - index,
    ts: new Date(Date.now() - index * 60_000).toISOString(),
    keyId: 'key_mock_01',
    keyName: '本地开发',
    keyPrefix: 'sk-ofa-1',
    accountId: 'acc_mock_cn_01',
    protocol: 'chat',
    model: 'hunyuan-large',
    statusCode: 200,
    firstTokenMs: 400,
    totalMs: 900,
    promptTokens: 100,
    completionTokens: 50,
    credit: 2,
    cacheHit: false,
    clientIp: '127.0.0.1',
    errorCode: null,
  }))
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('日志页 · 列表与错误码', () => {
  it('渲染元数据列，错误码转成可读文案', async () => {
    renderPage()

    const rows = await screen.findAllByTestId(/^log-row-/)
    expect(rows).toHaveLength(50)
    const row = screen.getByTestId('log-row-56')
    expect(within(row).getByText('429')).toBeInTheDocument()
    expect(within(row).getByText('Token 配额已用尽')).toBeInTheDocument()

    const unattributed = screen.getByTestId('log-row-58')
    expect(within(unattributed).getByText('未归属')).toBeInTheDocument()

    const forbidden = screen.getByTestId('log-row-55')
    expect(within(forbidden).getByText('密钥已停用')).toBeInTheDocument()
  })

  it('筛选会带上参数并重置分页', async () => {
    renderPage()
    await screen.findAllByTestId(/^log-row-/)

    fireEvent.change(screen.getByTestId('logs-key-filter'), { target: { value: 'key_mock_01' } })
    fireEvent.change(screen.getByTestId('logs-protocol-filter'), { target: { value: 'chat' } })
    fireEvent.click(screen.getByTestId('logs-apply'))

    await waitFor(() => {
      const requests = mockRequests().filter((request) => request.path.startsWith('/api/logs'))
      const last = requests.at(-1)?.path ?? ''
      expect(last).toContain('keyId=key_mock_01')
      expect(last).toContain('protocol=chat')
    })
  })

  it('状态区间筛选只留 4xx', async () => {
    renderPage()
    await screen.findAllByTestId(/^log-row-/)

    fireEvent.change(screen.getByTestId('logs-status-filter'), { target: { value: '4xx' } })
    fireEvent.click(screen.getByTestId('logs-apply'))

    await waitFor(() => {
      const requests = mockRequests().filter((request) => request.path.startsWith('/api/logs'))
      expect(requests.at(-1)?.path).toContain('status=4xx')
    })
    await waitFor(() => {
      const rows = screen.getAllByTestId(/^log-row-/)
      expect(rows.length).toBeGreaterThan(0)
      expect(rows.length).toBeLessThan(50)
    })
  })

  it('加载更多使用 nextCursor 取到第二页', async () => {
    renderPage()
    await waitFor(() => expect(screen.getAllByTestId(/^log-row-/)).toHaveLength(50))

    fireEvent.click(screen.getByTestId('logs-load-more'))

    await waitFor(() => expect(screen.getAllByTestId(/^log-row-/)).toHaveLength(60))
    expect(screen.queryByTestId('logs-load-more')).not.toBeInTheDocument()
    const requests = mockRequests().filter((request) => request.path.startsWith('/api/logs'))
    expect(requests.at(-1)?.path).toContain('cursor=11')
  })

  it('超过 100 行时虚拟化', async () => {
    vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(600)
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(1200)
    resetMock({ enabled: true, latencyMs: 0, gatewayLogs: makeLogs(120) })
    renderPage()

    await waitFor(() => expect(screen.getAllByTestId(/^log-row-/)).toHaveLength(50))
    fireEvent.click(screen.getByTestId('logs-load-more'))
    await waitFor(() => expect(screen.getAllByTestId(/^log-row-/)).toHaveLength(100))
    fireEvent.click(screen.getByTestId('logs-load-more'))
    await waitFor(() => expect(screen.queryByTestId('logs-load-more')).not.toBeInTheDocument())

    const rows = screen.getAllByTestId(/^log-row-/)
    expect(rows.length).toBeGreaterThan(0)
    expect(rows.length).toBeLessThan(120)
  })

  it('空数据展示空态', async () => {
    resetMock({ enabled: true, latencyMs: 0, gatewayLogs: [] })
    renderPage()

    expect(await screen.findByTestId('logs-empty')).toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('加载失败展示错误', async () => {
    vi.spyOn(api, 'listLogs').mockRejectedValue(new ApiError(422, 'invalid_request', 'status 非法'))
    renderPage()

    expect(await screen.findByRole('alert', {}, { timeout: 4_000 })).toHaveTextContent(
      '无法加载日志：status 非法',
    )
  })
})

describe('日志页 · 401', () => {
  it('未授权的查询错误显示管理端 token 输入', async () => {
    vi.spyOn(api, 'listLogs').mockRejectedValue(
      new ApiError(401, 'unauthorized', 'unauthorized'),
    )
    renderPage()

    expect(await screen.findByTestId('admin-token-prompt', {}, { timeout: 4_000 })).toBeInTheDocument()
    expect(screen.getByTestId('admin-token-input')).toHaveAttribute('type', 'password')
    expect(screen.getByText(/无法加载日志/)).toBeInTheDocument()
  })
})
