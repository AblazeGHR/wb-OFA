import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import KeysPage from './KeysPage'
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
        <KeysPage />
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

describe('密钥页 · 列表', () => {
  it('展示名称/前缀/状态/配额/过期', async () => {
    renderPage()

    const row = await screen.findByTestId('key-row-key_mock_01')
    expect(within(row).getByText('本地开发')).toBeInTheDocument()
    expect(within(row).getByText('sk-ofa-1…')).toBeInTheDocument()
    expect(within(row).getByText('启用')).toBeInTheDocument()
    expect(within(row).getByText('24,000 / 100,000')).toBeInTheDocument()
    expect(within(row).getByText('2 个来源 IP')).toBeInTheDocument()

    const disabled = screen.getByTestId('key-row-key_mock_02')
    expect(within(disabled).getByText('已停用')).toBeInTheDocument()
    expect(within(disabled).getByText('不限')).toBeInTheDocument()

    const expired = screen.getByTestId('key-row-key_mock_03')
    expect(within(expired).getByText('已过期')).toBeInTheDocument()
    expect(within(expired).getByText('5,000 / 5,000')).toBeInTheDocument()
  })

  it('没有密钥时显示空态', async () => {
    resetMock({ enabled: true, latencyMs: 0, gatewayKeys: [] })
    renderPage()

    expect(await screen.findByTestId('keys-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('keys-table')).not.toBeInTheDocument()
  })

  it('加载失败展示错误信息', async () => {
    vi.spyOn(api, 'listKeys').mockRejectedValue(new ApiError(403, 'unauthorized', '仅本机可访问'))
    renderPage()

    expect(await screen.findByRole('alert', {}, { timeout: 4_000 })).toHaveTextContent(
      '无法加载密钥：仅本机可访问',
    )
  })
})

describe('密钥页 · 创建', () => {
  it('创建成功后只展示一次明文，确认后回到列表', async () => {
    renderPage()
    await screen.findByTestId('keys-table')

    fireEvent.click(screen.getByTestId('key-create'))
    const nameInput = await screen.findByTestId('key-name')
    fireEvent.change(nameInput, { target: { value: 'e2e key' } })
    fireEvent.change(screen.getByTestId('key-quota'), { target: { value: '5000' } })
    fireEvent.click(screen.getByTestId('key-create-submit'))

    const secret = await screen.findByTestId('key-secret')
    expect(secret.textContent).toMatch(/^sk-ofa-/)
    expect(screen.getByTestId('secret-copy')).toBeInTheDocument()
    expect(screen.getByText(/唯一一次展示/)).toBeInTheDocument()

    const posts = mockRequests().filter((request) => request.method === 'POST' && request.path === '/api/keys')
    expect(posts[0].body).toMatchObject({ name: 'e2e key', tokenQuota: 5000 })

    fireEvent.click(screen.getByTestId('secret-ack'))
    await waitFor(() => expect(screen.queryByTestId('key-secret')).not.toBeInTheDocument())
    await waitFor(() => expect(screen.getAllByTestId(/^key-row-/)).toHaveLength(4))
  })

  it('配额非法时前端拦住并列出问题', async () => {
    renderPage()
    await screen.findByTestId('keys-table')

    fireEvent.click(screen.getByTestId('key-create'))
    fireEvent.change(await screen.findByTestId('key-name'), { target: { value: 'bad' } })
    fireEvent.change(screen.getByTestId('key-quota'), { target: { value: '0' } })
    fireEvent.click(screen.getByTestId('key-create-submit'))

    expect(await screen.findByTestId('key-create-problems')).toHaveTextContent(
      'tokenQuota 必须在 1..1000000000 之间',
    )
    expect(
      mockRequests().filter((request) => request.method === 'POST' && request.path === '/api/keys'),
    ).toHaveLength(0)
  })
})

describe('密钥页 · 状态变更', () => {
  it('停用走 PATCH disabled 并更新状态徽标', async () => {
    renderPage()
    await screen.findByTestId('key-row-key_mock_01')

    fireEvent.click(screen.getByTestId('key-toggle-key_mock_01'))
    fireEvent.click(await screen.findByTestId('key-confirm'))

    await waitFor(() =>
      expect(within(screen.getByTestId('key-row-key_mock_01')).getByText('已停用')).toBeInTheDocument(),
    )
    const patches = mockRequests().filter((request) => request.method === 'PATCH')
    expect(patches[0].body).toEqual({ disabled: true })
  })

  it('轮换后展示新明文并提示旧 key 立即失效', async () => {
    renderPage()
    await screen.findByTestId('key-row-key_mock_02')

    fireEvent.click(screen.getByTestId('key-rotate-key_mock_02'))
    expect(await screen.findByText(/旧明文立即失效/)).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('key-confirm'))

    expect(await screen.findByTestId('key-secret')).toHaveTextContent(/^sk-ofa-/)
    expect(screen.getByText(/轮换后旧明文已立即失效/)).toBeInTheDocument()
  })

  it('删除需要确认，确认后行消失', async () => {
    renderPage()
    await screen.findByTestId('key-row-key_mock_02')

    fireEvent.click(screen.getByTestId('key-delete-key_mock_02'))
    fireEvent.click(await screen.findByTestId('key-confirm'))

    await waitFor(() =>
      expect(screen.queryByTestId('key-row-key_mock_02')).not.toBeInTheDocument(),
    )
  })
})

describe('密钥页 · 用量详情', () => {
  it('抽屉展示窗口/累计/top 模型/IP 与懒加载趋势图', async () => {
    renderPage()
    await screen.findByTestId('key-row-key_mock_01')

    fireEvent.click(screen.getByTestId('key-open-key_mock_01'))

    const panel = await screen.findByTestId('key-detail')
    expect(await within(panel).findByText('窗口请求')).toBeInTheDocument()
    expect(await within(panel).findByTestId('trend-chart')).toBeInTheDocument()
    expect(within(panel).getByText('Top 模型')).toBeInTheDocument()
    expect(within(panel).getByText('127.0.0.1')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('key-detail-close'))
    await waitFor(() => expect(screen.queryByTestId('key-detail')).not.toBeInTheDocument())
  })
})

describe('密钥页 · 401', () => {
  it('未授权的查询错误显示管理端 token 输入', async () => {
    vi.spyOn(api, 'listKeys').mockRejectedValue(
      new ApiError(401, 'unauthorized', 'unauthorized'),
    )
    renderPage()

    expect(await screen.findByTestId('admin-token-prompt', {}, { timeout: 4_000 })).toBeInTheDocument()
    expect(screen.getByTestId('admin-token-input')).toHaveAttribute('type', 'password')
    expect(screen.getByText(/无法加载密钥/)).toBeInTheDocument()
  })
})
