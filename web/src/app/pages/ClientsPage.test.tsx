import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ClientsPage from './ClientsPage'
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
        <ClientsPage />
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

describe('本机页 · 五端探测', () => {
  it('渲染五个客户端及安装/运行/版本/当前账号', async () => {
    renderPage()

    const workbuddy = await screen.findByTestId('client-card-workbuddy')
    expect(screen.getAllByTestId(/^client-card-/)).toHaveLength(5)
    expect(within(workbuddy).getByText('已安装')).toBeInTheDocument()
    expect(within(workbuddy).getByText('运行中')).toBeInTheDocument()
    expect(within(workbuddy).getByText('v5.5.3')).toBeInTheDocument()
    expect(screen.getByTestId('client-account-workbuddy')).toHaveTextContent('未记录')

    const vscode = screen.getByTestId('client-card-vscode')
    expect(within(vscode).getByText('未安装')).toBeInTheDocument()
    expect(within(vscode).getByText('未运行')).toBeInTheDocument()
  })

  it('runningKnown=false 显示运行状态未知，不支持的端禁用切号', async () => {
    renderPage()

    const jetbrains = await screen.findByTestId('client-card-jetbrains')
    expect(within(jetbrains).getByText('运行状态未知')).toBeInTheDocument()
    expect(within(jetbrains).getByText('不支持切号')).toBeInTheDocument()
    expect(within(jetbrains).getByText('当前平台未实现')).toBeInTheDocument()
    expect(screen.getByTestId('client-switch-jetbrains')).toBeDisabled()
  })

  it('sidecar 503 时给出明确提示与重试', async () => {
    vi.spyOn(api, 'listClients').mockRejectedValue(
      new ApiError(503, 'sidecar_unavailable', 'sidecar 未运行'),
    )
    renderPage()

    expect(
      await screen.findByTestId('clients-sidecar-down', {}, { timeout: 4_000 }),
    ).toHaveTextContent('sidecar 未运行')
    expect(screen.getByTestId('clients-retry')).toBeInTheDocument()
    expect(screen.getByTestId('client-switch-workbuddy')).toBeDisabled()
  })
})

describe('本机页 · 切号', () => {
  it('从卡片进入切号：目标预填，完成后探测回源显示当前账号', async () => {
    renderPage()
    await screen.findByTestId('client-card-workbuddy')

    fireEvent.click(screen.getByTestId('client-switch-workbuddy'))

    expect(await screen.findByTestId('switch-target')).toHaveValue('workbuddy')
    expect(screen.getByTestId('switch-account')).toHaveValue('acc_mock_cn_01')

    fireEvent.click(screen.getByTestId('switch-submit'))

    await waitFor(
      () => expect(screen.getByTestId('switch-job-banner')).toHaveTextContent('切号完成'),
      { timeout: 12_000 },
    )
    // 终态后 clients 回源：卡片显示新账号昵称
    await waitFor(
      () =>
        expect(screen.getByTestId('client-account-workbuddy')).toHaveTextContent('Ablaze'),
      { timeout: 12_000 },
    )
  })

  it('提交的参数带目标/账号/重启开关', async () => {
    renderPage()
    await screen.findByTestId('client-card-ide')

    fireEvent.click(screen.getByTestId('client-switch-ide'))
    fireEvent.click(await screen.findByTestId('switch-restart'))
    fireEvent.click(screen.getByTestId('switch-submit'))

    await waitFor(() => {
      const posts = mockRequests().filter(
        (request) => request.method === 'POST' && request.path === '/api/switch',
      )
      expect(posts).toHaveLength(1)
      expect(posts[0].body).toMatchObject({
        target: 'ide',
        accountId: 'acc_mock_cn_01',
        options: { restart: false },
      })
    })
  })
})

describe('本机页 · 401', () => {
  it('未授权的查询错误显示管理端 token 输入', async () => {
    vi.spyOn(api, 'listClients').mockRejectedValue(
      new ApiError(401, 'unauthorized', 'unauthorized'),
    )
    renderPage()

    expect(await screen.findByTestId('admin-token-prompt', {}, { timeout: 4_000 })).toBeInTheDocument()
    expect(screen.getByTestId('admin-token-input')).toHaveAttribute('type', 'password')
    expect(screen.getByText(/无法探测客户端/)).toBeInTheDocument()
  })
})

describe('本机页 · accountIds', () => {
  it('当前账号标签优先用 accountIds 映射昵称，多账号并列展示', async () => {
    renderPage()

    const ide = await screen.findByTestId('client-account-ide')
    expect(ide).toHaveTextContent('Ablaze、Nova')
  })
})
