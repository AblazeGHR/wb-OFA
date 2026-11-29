import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AutostartSection } from './AutostartSection'
import { ToastProvider } from '../../app/ui/toast'
import { ApiError, api } from '../../lib/api'
import { mockRequests, resetMock } from '../../lib/mock'

function renderSection() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <AutostartSection />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

/** 等查询回填（开关在 pending 时是禁用的）。 */
async function findReadyToggle() {
  const toggle = await screen.findByTestId('autostart-switch')
  await waitFor(() => expect(toggle).toBeEnabled())
  return toggle
}

function putRequests() {
  return mockRequests().filter(
    (request) => request.method === 'PUT' && request.path === '/api/system/autostart',
  )
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('设置页 · 开机自启', () => {
  it('读取状态：默认关闭，开关可用', async () => {
    renderSection()

    const toggle = await findReadyToggle()
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText(/当前用户级自启，无需管理员权限/)).toBeInTheDocument()
    expect(screen.getByText(/数据目录保持不变/)).toBeInTheDocument()
  })

  it('开启时 PUT enabled=true 并回显开启状态', async () => {
    renderSection()
    const toggle = await findReadyToggle()

    fireEvent.click(toggle)

    await waitFor(() => {
      const puts = putRequests()
      expect(puts).toHaveLength(1)
      expect(puts[0].body).toEqual({ enabled: true })
    })
    expect(await screen.findByText('已开启开机自启')).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByTestId('autostart-switch')).toHaveAttribute('aria-checked', 'true'),
    )
  })

  it('关闭时 PUT enabled=false', async () => {
    resetMock({ enabled: true, latencyMs: 0, autostart: { enabled: true } })
    renderSection()
    const toggle = await findReadyToggle()
    expect(toggle).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(toggle)

    await waitFor(() => {
      const puts = putRequests()
      expect(puts).toHaveLength(1)
      expect(puts[0].body).toEqual({ enabled: false })
    })
    expect(await screen.findByText('已关闭开机自启')).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByTestId('autostart-switch')).toHaveAttribute('aria-checked', 'false'),
    )
  })

  it('写入失败时回滚，UI 保持旧值并提示错误', async () => {
    renderSection()
    const toggle = await findReadyToggle()
    expect(toggle).toHaveAttribute('aria-checked', 'false')

    vi.spyOn(api, 'setAutostart').mockRejectedValue(
      new ApiError(500, 'autostart_failed', '写入登录项失败'),
    )

    fireEvent.click(toggle)

    expect(await screen.findByTestId('autostart-save-error')).toHaveTextContent('写入登录项失败')
    await waitFor(() =>
      expect(screen.getByTestId('autostart-switch')).toHaveAttribute('aria-checked', 'false'),
    )
  })

  it('非 Windows 平台：开关禁用并说明仅 Windows', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      autostart: { supported: false, enabled: false, detail: '当前平台未实现' },
    })
    renderSection()

    const toggle = await screen.findByTestId('autostart-switch')
    await waitFor(() => expect(screen.getByTestId('autostart-unsupported')).toBeInTheDocument())
    expect(toggle).toBeDisabled()
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByTestId('autostart-unsupported')).toHaveTextContent('仅 Windows')
    expect(screen.getByTestId('autostart-unsupported')).toHaveTextContent('当前平台未实现')
  })

  it('读取失败时给出错误与重试', async () => {
    vi.spyOn(api, 'getAutostart').mockRejectedValue(
      new ApiError(503, 'sidecar_unavailable', 'sidecar 未运行'),
    )
    renderSection()

    const alert = await screen.findByTestId('autostart-error', {}, { timeout: 4_000 })
    expect(alert).toHaveTextContent('sidecar 未运行')
    expect(screen.getByTestId('autostart-retry')).toBeInTheDocument()
    expect(screen.getByTestId('autostart-switch')).toBeDisabled()
  })
})
