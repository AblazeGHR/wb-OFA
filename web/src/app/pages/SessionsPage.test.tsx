import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SessionsPage from './SessionsPage'
import { ToastProvider } from '../ui/toast'
import { ApiError, api } from '../../lib/api'
import { mockRequests, resetMock } from '../../lib/mock'

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <SessionsPage />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

beforeEach(() => {
  resetMock({
    enabled: true,
    latencyMs: 0,
    sessionIds: { workbuddy: ['s1', 's2-dup', 's3-err'], ide: ['i1'] },
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('会话页 · 列表', () => {
  it('按账号列出会话并显示消息数/大小/工作区', async () => {
    renderPage()

    expect(await screen.findAllByTestId(/^session-row-/)).toHaveLength(3)
    expect(screen.getByText('WorkBuddy 会话 1')).toBeInTheDocument()
    const row = screen.getByTestId('session-row-s1')
    expect(within(row).getByText('4')).toBeInTheDocument()
    expect(within(row).getByText('2.0 KB')).toBeInTheDocument()
    expect(within(row).getByText('proj-1')).toBeInTheDocument()
  })

  it('切换客户端会带 client 参数重新请求', async () => {
    renderPage()
    await screen.findAllByTestId(/^session-row-/)

    fireEvent.change(screen.getByTestId('sessions-client'), { target: { value: 'ide' } })

    await waitFor(() => expect(screen.getAllByTestId(/^session-row-/)).toHaveLength(1))
    const requests = mockRequests().filter((request) => request.path.startsWith('/api/sessions?'))
    expect(requests.at(-1)?.path).toContain('client=ide')
  })

  it('sidecar 503 时提示并禁用复制，可重试', async () => {
    vi.spyOn(api, 'listSessions').mockRejectedValue(
      new ApiError(503, 'sidecar_unavailable', 'sidecar 未运行'),
    )
    renderPage()

    expect(
      await screen.findByTestId('sessions-sidecar-down', {}, { timeout: 4_000 }),
    ).toBeInTheDocument()
    expect(screen.getByTestId('sessions-retry')).toBeInTheDocument()
    expect(screen.getByTestId('sessions-copy-selected')).toBeDisabled()
  })

  it('没有账号时提示先去账号页登录', async () => {
    resetMock({ enabled: true, latencyMs: 0, accounts: [] })
    renderPage()

    expect(await screen.findByTestId('sessions-no-accounts')).toBeInTheDocument()
  })
})

describe('会话页 · 详情', () => {
  it('点击标题打开抽屉，显示首条用户消息摘要', async () => {
    renderPage()
    await screen.findAllByTestId(/^session-row-/)

    fireEvent.click(screen.getByTestId('session-open-s1'))

    expect(await screen.findByTestId('session-detail')).toBeInTheDocument()
    expect(await screen.findByTestId('session-first-message')).toHaveTextContent('首条用户消息摘要')
    expect(within(screen.getByTestId('session-detail')).getByText('4')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('session-detail-close'))
    await waitFor(() => expect(screen.queryByTestId('session-detail')).not.toBeInTheDocument())
  })
})

describe('会话页 · 复制', () => {
  it('复制选中会话后展示 job 进度、逐条状态与关联建议', async () => {
    renderPage()
    await screen.findAllByTestId(/^session-row-/)

    fireEvent.click(screen.getByTestId('session-check-s1'))
    fireEvent.click(screen.getByTestId('session-check-s2-dup'))
    fireEvent.click(screen.getByTestId('session-check-s3-err'))
    fireEvent.click(screen.getByTestId('sessions-copy-selected'))

    await waitFor(() => {
      const target = screen.getByTestId('copy-target') as HTMLSelectElement
      expect(target.value).not.toBe('')
    })
    fireEvent.click(screen.getByTestId('copy-submit'))

    expect(await screen.findByTestId('copy-job-banner')).toBeInTheDocument()
    const result = await screen.findByTestId('copy-result', {}, { timeout: 12_000 })
    expect(result).toHaveTextContent('已复制')
    expect(result).toHaveTextContent('已存在')
    expect(result).toHaveTextContent('失败')
    expect(within(result).getAllByText(/s1-copy-mock/).length).toBeGreaterThan(0)

    const link = screen.getByTestId('copy-link-suggestion')
    expect(link).toHaveTextContent('仅展示')
    expect(link).toHaveTextContent('s1-copy-mock')

    const posts = mockRequests().filter(
      (request) => request.method === 'POST' && request.path === '/api/sessions/copy',
    )
    expect(posts[0].body).toMatchObject({
      client: 'workbuddy',
      fromAccountId: 'acc_mock_cn_01',
      toAccountId: 'acc_mock_ai_01',
      sessionIds: ['s1', 's2-dup', 's3-err'],
    })
  })

  it('复制冲突 409 时给出明确文案', async () => {
    vi.spyOn(api, 'copySessions').mockRejectedValue(
      new ApiError(409, 'session_copy_in_progress', '已有会话复制任务在执行'),
    )
    renderPage()
    await screen.findAllByTestId(/^session-row-/)

    fireEvent.click(screen.getByTestId('session-check-s1'))
    fireEvent.click(screen.getByTestId('sessions-copy-selected'))
    await waitFor(() => {
      const target = screen.getByTestId('copy-target') as HTMLSelectElement
      expect(target.value).not.toBe('')
    })
    fireEvent.click(screen.getByTestId('copy-submit'))

    expect(await screen.findByTestId('copy-error')).toHaveTextContent('已有会话复制任务')
  })
})

describe('会话页 · 虚拟化', () => {
  it('超过 100 行时只渲染可视行', async () => {
    vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(600)
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(1000)
    resetMock({ enabled: true, latencyMs: 0, sessionCounts: { workbuddy: 120 } })
    renderPage()

    await screen.findByRole('table', { name: '会话列表' })
    await waitFor(() => {
      const rows = screen.getAllByTestId(/^session-row-/)
      expect(rows.length).toBeGreaterThan(0)
      expect(rows.length).toBeLessThan(120)
    })
  })
})

describe('会话页 · 客户端范围', () => {
  it('支持切换到 VS Code 客户端并按 client 请求', async () => {
    renderPage()
    await screen.findAllByTestId(/^session-row-/)

    fireEvent.change(screen.getByTestId('sessions-client'), { target: { value: 'vscode' } })

    await waitFor(() => {
      const requests = mockRequests().filter((request) =>
        request.path.startsWith('/api/sessions?'),
      )
      expect(requests.at(-1)?.path).toContain('client=vscode')
    })
    await waitFor(() => expect(screen.getAllByTestId(/^session-row-/)).toHaveLength(4))
  })
})

describe('会话页 · 401', () => {
  it('未授权的查询错误显示管理端 token 输入', async () => {
    vi.spyOn(api, 'listSessions').mockRejectedValue(
      new ApiError(401, 'unauthorized', 'unauthorized'),
    )
    renderPage()

    expect(await screen.findByTestId('admin-token-prompt', {}, { timeout: 4_000 })).toBeInTheDocument()
    expect(screen.getByTestId('admin-token-input')).toHaveAttribute('type', 'password')
    expect(screen.getByText(/无法读取会话/)).toBeInTheDocument()
  })
})

function copyLink(sourceSessionId: string, status: string) {
  return {
    id: `link-${sourceSessionId}`,
    client: 'workbuddy',
    sourceAccountId: 'acc_mock_cn_01',
    sourceSessionId,
    title: sourceSessionId,
    baselineHash: 'hash',
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    copies: [
      {
        accountId: 'acc_mock_ai_01',
        sessionId: `${sourceSessionId}-copy`,
        baselineHash: 'hash',
        status,
        updatedAt: new Date().toISOString(),
      },
    ],
  }
}

describe('会话页 · 复制状态与排序', () => {
  it('表格显示复制状态，并按状态筛选', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      sessionIds: { workbuddy: ['s1', 's2-dup', 's3-err'] },
      sessionLinks: {
        links: [
          copyLink('s1', 'appended'),
          copyLink('s2-dup', 'conflict'),
          copyLink('s3-err', 'error'),
        ],
      },
    })
    renderPage()

    await screen.findAllByTestId(/^session-row-/)
    expect(screen.getByTestId('session-copy-s1')).toHaveTextContent('已复制')
    expect(screen.getByTestId('session-copy-s2-dup')).toHaveTextContent('冲突')
    expect(screen.getByTestId('session-copy-s3-err')).toHaveTextContent('失败')

    fireEvent.change(screen.getByTestId('sessions-status'), { target: { value: 'conflict' } })
    await waitFor(() => expect(screen.getAllByTestId(/^session-row-/)).toHaveLength(1))
    expect(screen.getByTestId('session-row-s2-dup')).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('sessions-status'), { target: { value: 'failed' } })
    await waitFor(() => expect(screen.getAllByTestId(/^session-row-/)).toHaveLength(1))
    expect(screen.getByTestId('session-row-s3-err')).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('sessions-status'), { target: { value: 'copied' } })
    await waitFor(() => expect(screen.getAllByTestId(/^session-row-/)).toHaveLength(1))
    expect(screen.getByTestId('session-row-s1')).toBeInTheDocument()
  })

  it('状态筛选无结果时给出空态', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      sessionIds: { workbuddy: ['s1'] },
      sessionLinks: { links: [] },
    })
    renderPage()
    await screen.findAllByTestId(/^session-row-/)

    fireEvent.change(screen.getByTestId('sessions-status'), { target: { value: 'conflict' } })

    expect(await screen.findByTestId('sessions-filter-empty')).toBeInTheDocument()
    expect(screen.queryAllByTestId(/^session-row-/)).toHaveLength(0)
  })

  it('支持最近/最早排序', async () => {
    renderPage()
    await screen.findAllByTestId(/^session-row-/)

    fireEvent.change(screen.getByTestId('sessions-sort'), { target: { value: 'oldest' } })

    await waitFor(() => {
      const rows = screen.getAllByTestId(/^session-row-/)
      expect(rows[0]).toHaveAttribute('data-testid', 'session-row-s3-err')
    })
  })
})
