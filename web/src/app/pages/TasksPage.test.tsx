import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import TasksPage from './TasksPage'
import { ToastProvider } from '../ui/toast'
import { ApiError, api } from '../../lib/api'
import { mockRequests, resetMock } from '../../lib/mock'
import { logsRefetchInterval } from '../../features/tasks/queries'
import type { CheckinKind, CheckinLog } from '../../lib/types'

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <TasksPage />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

const KINDS: CheckinKind[] = ['checkin', 'active', 'keepalive', 'travel']

/** id 越大越新；与后端一致按 id 倒序返回。 */
function makeLogs(count: number, accountId = 'acc_mock_cn_01'): CheckinLog[] {
  return Array.from({ length: count }, (_, index) => ({
    id: index + 1,
    accountId,
    kind: KINDS[index % KINDS.length],
    status: 'ok' as const,
    message: `记录 ${index + 1}`,
    createdAt: new Date(Date.now() - (count - index) * 60_000).toISOString(),
  }))
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0, checkinLogs: makeLogs(6) })
})

describe('任务日志 · 自动刷新策略', () => {
  it('可见时 30s 刷新，隐藏时暂停', () => {
    expect(logsRefetchInterval(true)).toBe(30_000)
    expect(logsRefetchInterval(false)).toBe(false)
  })
})

describe('任务记录页 · 列表', () => {
  it('按 id 倒序渲染日志并解析账号昵称', async () => {
    renderPage()

    const rows = await screen.findAllByTestId(/^log-row-/)
    expect(rows).toHaveLength(6)
    expect(within(rows[0]).getByText('记录 6')).toBeInTheDocument()
    expect(within(rows[0]).getByText('Ablaze')).toBeInTheDocument()
    // id 6 的类型是 active，id 5 才是签到
    expect(within(rows[0]).getByText('活跃')).toBeInTheDocument()
    expect(within(rows[1]).getByText('签到')).toBeInTheDocument()
  })

  it('默认请求最近 50 条，且不带契约里不存在的参数', async () => {
    renderPage()
    await screen.findAllByTestId(/^log-row-/)

    const requests = mockRequests().filter((request) =>
      request.path.startsWith('/api/checkin/logs'),
    )
    expect(requests[0].path).toContain('limit=50')
    expect(requests[0].path).not.toContain('kind=')
    expect(requests[0].path).not.toContain('before=')
  })

  it('按账号筛选会带上 accountId 参数', async () => {
    resetMock({ enabled: true, latencyMs: 0, checkinLogs: makeLogs(4, 'acc_mock_ai_01') })
    renderPage()
    await screen.findAllByTestId(/^log-row-/)

    fireEvent.change(screen.getByTestId('logs-account-filter'), {
      target: { value: 'acc_mock_ai_01' },
    })

    await waitFor(() => {
      const requests = mockRequests().filter((request) =>
        request.path.startsWith('/api/checkin/logs'),
      )
      expect(requests.at(-1)?.path).toContain('accountId=acc_mock_ai_01')
    })
  })

  it('切换条数会重新请求并刷新列表', async () => {
    resetMock({ enabled: true, latencyMs: 0, checkinLogs: makeLogs(80) })
    renderPage()
    await waitFor(() => expect(screen.getAllByTestId(/^log-row-/)).toHaveLength(50))

    fireEvent.change(screen.getByTestId('logs-limit'), { target: { value: '200' } })

    // 80 行低于虚拟化阈值，可以全量断言
    await waitFor(() => expect(screen.getAllByTestId(/^log-row-/)).toHaveLength(80))
    const requests = mockRequests().filter((request) => request.path.startsWith('/api/checkin/logs'))
    expect(requests.at(-1)?.path).toContain('limit=200')
  })

  it('清除筛选后恢复全部记录', async () => {
    renderPage()
    await screen.findAllByTestId(/^log-row-/)

    // 记录都属于 cn_01，筛选 Nova 得到空集
    fireEvent.change(screen.getByTestId('logs-account-filter'), {
      target: { value: 'acc_mock_ai_01' },
    })
    await screen.findByTestId('logs-empty')

    fireEvent.click(screen.getByTestId('logs-clear-filters'))
    await waitFor(() => expect(screen.getAllByTestId(/^log-row-/)).toHaveLength(6))
  })
})

describe('任务记录页 · 虚拟化', () => {
  it('超过 100 行时只渲染可视行', async () => {
    // jsdom 的 clientHeight 恒为 0，虚拟化需要可见高度才会渲染行
    vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(600)
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(1000)
    resetMock({ enabled: true, latencyMs: 0, checkinLogs: makeLogs(120) })
    renderPage()

    await waitFor(() => expect(screen.getAllByTestId(/^log-row-/)).toHaveLength(50))
    fireEvent.change(screen.getByTestId('logs-limit'), { target: { value: '500' } })

    await waitFor(() => {
      const rows = screen.getAllByTestId(/^log-row-/)
      expect(rows.length).toBeGreaterThan(0)
      expect(rows.length).toBeLessThan(120)
    })
  })
})

describe('任务记录页 · 空态与错误态', () => {
  it('没有记录时显示空态而不是表格', async () => {
    resetMock({ enabled: true, latencyMs: 0, checkinLogs: [] })
    renderPage()

    expect(await screen.findByTestId('logs-empty')).toBeInTheDocument()
    expect(screen.getByText('暂无任务记录')).toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('401 时展示管理端 token 输入框', async () => {
    vi.spyOn(api, 'listCheckinLogs').mockRejectedValue(
      new ApiError(401, 'unauthorized', '管理员 token 无效或缺失'),
    )
    renderPage()

    expect(await screen.findByTestId('admin-token-prompt', {}, { timeout: 4_000 })).toBeInTheDocument()
    expect(screen.getByTestId('admin-token-input')).toHaveAttribute('type', 'password')
  })

  it('请求失败时显示错误态而不是空态', async () => {
    vi.spyOn(api, 'listCheckinLogs').mockRejectedValue(
      new ApiError(502, 'upstream_error', '上游错误'),
    )
    renderPage()

    expect(await screen.findByRole('alert', {}, { timeout: 4_000 })).toHaveTextContent(
      '无法加载任务记录：上游错误',
    )
    expect(screen.queryByTestId('logs-empty')).not.toBeInTheDocument()
  })
})
