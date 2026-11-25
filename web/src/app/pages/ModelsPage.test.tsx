import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ModelsPage from './ModelsPage'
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
        <ModelsPage />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

describe('模型中心 · 列表', () => {
  it('展示 id/显示名/上下文/能力/实测积分，倍率与缺失值显示未提供', async () => {
    renderPage()

    const row = await screen.findByTestId('model-row-hunyuan-large')
    expect(within(row).getByText('混元 Large')).toBeInTheDocument()
    expect(within(row).getByText('128K')).toBeInTheDocument()
    expect(within(row).getByText('对话')).toBeInTheDocument()
    expect(within(row).getByText('流式')).toBeInTheDocument()
    expect(within(row).getByText('4.2')).toBeInTheDocument()
    expect(within(row).getAllByText('未提供').length).toBeGreaterThan(0)

    const aliasRow = screen.getByTestId('model-row-gpt-4o')
    expect(within(aliasRow).getByText('别名')).toBeInTheDocument()
    expect(within(aliasRow).getByText(/gpt-4o → hunyuan-large/)).toBeInTheDocument()
  })

  it('搜索按 id/显示名过滤', async () => {
    renderPage()
    await screen.findByTestId('models-table')

    fireEvent.change(screen.getByTestId('models-search'), { target: { value: 'claude' } })

    await waitFor(() => expect(screen.queryByTestId('model-row-hunyuan-large')).not.toBeInTheDocument())
    expect(screen.getByTestId('model-row-claude-sonnet-4')).toBeInTheDocument()
  })

  it('能力筛选与实测积分排序', async () => {
    renderPage()
    await screen.findByTestId('models-table')

    fireEvent.change(screen.getByTestId('models-capability'), { target: { value: 'chat' } })
    expect(screen.getAllByTestId(/^model-row-/)).toHaveLength(4)

    fireEvent.change(screen.getByTestId('models-sort'), { target: { value: 'credits' } })
    const rows = screen.getAllByTestId(/^model-row-/)
    expect(rows[0]).toHaveAttribute('data-testid', 'model-row-hunyuan-large')
    expect(rows[1]).toHaveAttribute('data-testid', 'model-row-deepseek-chat')
  })

  it('筛选无结果时给出提示', async () => {
    renderPage()
    await screen.findByTestId('models-table')

    fireEvent.change(screen.getByTestId('models-search'), { target: { value: 'zzz' } })
    expect(await screen.findByTestId('models-filtered-empty')).toBeInTheDocument()
  })
})

describe('模型中心 · 刷新与来源', () => {
  it('刷新走 refresh=true，来源变为上游探测', async () => {
    renderPage()
    await screen.findByTestId('models-table')
    expect(screen.getByTestId('models-source')).toHaveTextContent('缓存')

    fireEvent.click(screen.getByTestId('models-refresh'))

    await waitFor(() => expect(screen.getByTestId('models-source')).toHaveTextContent('上游探测'))
    const requests = mockRequests().filter((request) => request.path.startsWith('/api/models'))
    expect(requests.at(-1)?.path).toBe('/api/models?refresh=true')
  })

  it('上游探测失败时回退静态清单', async () => {
    resetMock({ enabled: true, latencyMs: 0, gatewayModelsProbeFails: true })
    renderPage()
    await screen.findByTestId('models-table')

    fireEvent.click(screen.getByTestId('models-refresh'))

    await waitFor(() => expect(screen.getByTestId('models-source')).toHaveTextContent('静态兜底'))
    expect(screen.getByTestId('model-row-deepseek-chat')).toBeInTheDocument()
    expect(screen.queryByTestId('model-row-hunyuan-large')).not.toBeInTheDocument()
  })

  it('空目录展示空态', async () => {
    resetMock({ enabled: true, latencyMs: 0, gatewayModels: [] })
    renderPage()

    expect(await screen.findByTestId('models-empty')).toBeInTheDocument()
  })

  it('401 时给出管理端 token 输入框', async () => {
    vi.spyOn(api, 'listModels').mockRejectedValue(new ApiError(401, 'unauthorized', '管理员 token 无效或缺失'))
    renderPage()

    expect(await screen.findByTestId('admin-token-prompt', {}, { timeout: 4_000 })).toBeInTheDocument()
  })
})
