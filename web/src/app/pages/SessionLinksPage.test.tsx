import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SessionLinksPage from './SessionLinksPage'
import { ToastProvider } from '../ui/toast'
import { ApiError, api } from '../../lib/api'
import { resetMock } from '../../lib/mock'

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <SessionLinksPage />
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

describe('关联会话页 · 列表', () => {
  it('展示关联组与副本状态', async () => {
    renderPage()

    const card = await screen.findByTestId('link-card-link_mock_01')
    expect(within(card).getByText('重构登录流程')).toBeInTheDocument()
    expect(within(card).getByText('WorkBuddy')).toBeInTheDocument()
    expect(within(card).getByText('冲突')).toBeInTheDocument()
    expect(within(card).getByText('acc_mock_ai_01')).toBeInTheDocument()
    expect(screen.getByTestId('link-card-link_mock_02')).toBeInTheDocument()
  })

  it('按客户端筛选', async () => {
    renderPage()
    await screen.findByTestId('link-card-link_mock_01')

    fireEvent.change(screen.getByTestId('links-client'), { target: { value: 'ide' } })

    await waitFor(() => expect(screen.queryByTestId('link-card-link_mock_01')).not.toBeInTheDocument())
    expect(await screen.findByTestId('link-card-link_mock_02')).toBeInTheDocument()
  })

  it('空数据显示空态', async () => {
    resetMock({ enabled: true, latencyMs: 0, sessionLinks: { links: [] } })
    renderPage()

    expect(await screen.findByTestId('links-empty')).toBeInTheDocument()
  })

  it('sidecar 503 时提示并可重试', async () => {
    resetMock({ enabled: true, latencyMs: 0, sidecarDown: true })
    renderPage()

    expect(
      await screen.findByTestId('links-sidecar-down', {}, { timeout: 4_000 }),
    ).toBeInTheDocument()
    expect(screen.getByTestId('links-retry')).toBeInTheDocument()
  })
})

describe('关联会话页 · 同步', () => {
  it('同步全部：追加成功 + 冲突提示，可覆盖重试', async () => {
    renderPage()
    await screen.findByTestId('link-card-link_mock_01')

    fireEvent.click(screen.getByTestId('link-sync-link_mock_01'))

    const result = await screen.findByTestId('link-result-link_mock_01')
    expect(result).toHaveTextContent('同步结果')
    expect(within(result).getByText('已追加')).toBeInTheDocument()
    expect(within(result).getByText('冲突')).toBeInTheDocument()
    const overwrite = screen.getByTestId('link-overwrite-link_mock_01')

    fireEvent.click(overwrite)

    await waitFor(() => {
      const refreshed = screen.getByTestId('link-result-link_mock_01')
      expect(within(refreshed).getAllByText('已覆盖').length).toBeGreaterThan(0)
      expect(within(refreshed).queryByText('冲突')).not.toBeInTheDocument()
    })
  })

  it('单副本同步只提交 targetAccountId', async () => {
    renderPage()
    await screen.findByTestId('link-card-link_mock_01')

    fireEvent.click(screen.getByTestId('link-sync-copy-link_mock_01-acc_mock_ai_01'))

    const result = await screen.findByTestId('link-result-link_mock_01')
    expect(within(result).getByText('acc_mock_ai_01')).toBeInTheDocument()
    expect(within(result).queryByText('acc_mock_cn_02')).not.toBeInTheDocument()
  })

  it('删除需要二次确认，确认后卡片消失', async () => {
    renderPage()
    await screen.findByTestId('link-card-link_mock_02')

    fireEvent.click(screen.getByTestId('link-delete-link_mock_02'))
    fireEvent.click(await screen.findByTestId('link-delete-confirm'))

    await waitFor(() =>
      expect(screen.queryByTestId('link-card-link_mock_02')).not.toBeInTheDocument(),
    )
  })
})

describe('关联会话页 · 401', () => {
  it('未授权的查询错误显示管理端 token 输入', async () => {
    vi.spyOn(api, 'listSessionLinks').mockRejectedValue(
      new ApiError(401, 'unauthorized', 'unauthorized'),
    )
    renderPage()

    expect(await screen.findByTestId('admin-token-prompt', {}, { timeout: 4_000 })).toBeInTheDocument()
    expect(screen.getByTestId('admin-token-input')).toHaveAttribute('type', 'password')
    expect(screen.getByText(/无法加载关联/)).toBeInTheDocument()
  })
})
