import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { LoginFlowStatus, Variant } from '../../lib/types'
import { LoginDialog } from './LoginDialog'
import { ToastProvider } from '../../app/ui/toast'

const mocks = vi.hoisted(() => ({
  startLogin: vi.fn(),
  getLoginFlow: vi.fn(),
  cancelLogin: vi.fn(),
}))

vi.mock('../../lib/api', () => ({
  api: mocks,
  describeError: (error: unknown) => (error instanceof Error ? error.message : String(error)),
}))

const DATA_URL = 'data:image/png;base64,MOCKQR'
let sequence: LoginFlowStatus[] = ['pending']
let pollIndex = 0
let flowCounter = 0

beforeEach(() => {
  mocks.startLogin.mockReset()
  mocks.getLoginFlow.mockReset()
  mocks.cancelLogin.mockReset()
  pollIndex = 0
  flowCounter = 0

  mocks.startLogin.mockImplementation(async (variant: Variant) => {
    flowCounter += 1
    return {
      flowId: `flow_${flowCounter}`,
      variant,
      qrImageDataUrl: DATA_URL,
      expiresAt: new Date(Date.now() + 120_000).toISOString(),
      pollIntervalMs: 20,
    }
  })

  mocks.getLoginFlow.mockImplementation(async (flowId: string) => {
    const status = sequence[Math.min(pollIndex, sequence.length - 1)] ?? 'pending'
    pollIndex += 1
    return {
      flowId,
      status,
      account:
        status === 'confirmed'
          ? {
              id: 'acc_new',
              variant: 'cn',
              nickname: '扫码账号 4',
              uidMasked: 'u***7004',
              status: 'active',
              tokenExpiresAt: null,
              credits: null,
              lastCheckinAt: null,
              createdAt: '2026-11-25T22:00:00+08:00',
              updatedAt: '2026-11-25T22:00:00+08:00',
            }
          : null,
      error: status === 'expired' ? '二维码已过期' : null,
    }
  })

  mocks.cancelLogin.mockResolvedValue(undefined)
})

function renderDialog() {
  const onClose = vi.fn()
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <LoginDialog open onClose={onClose} />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { onClose, queryClient }
}

describe('登录弹窗 · 选择版本', () => {
  it('先选择版本，拿到二维码后按 pollIntervalMs 轮询', async () => {
    sequence = ['pending']
    renderDialog()

    expect(screen.getByTestId('login-choose')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /国内版/ }))

    const qr = await screen.findByTestId('login-qr')
    expect(qr).toHaveAttribute('src', DATA_URL)
    expect(mocks.startLogin).toHaveBeenCalledWith('cn')

    expect(await screen.findByText('等待扫码')).toBeInTheDocument()
    await waitFor(() => expect(mocks.getLoginFlow.mock.calls.length).toBeGreaterThanOrEqual(2))
  })

  it('已扫码时提示在手机上确认', async () => {
    sequence = ['scanned']
    renderDialog()

    fireEvent.click(screen.getByRole('button', { name: /国际版/ }))

    expect(await screen.findByText('已扫码，待确认')).toBeInTheDocument()
    expect(mocks.startLogin).toHaveBeenCalledWith('ai')
  })
})

describe('登录弹窗 · 状态流转', () => {
  it('confirmed 后自动关闭并提示，不展示任何 token', async () => {
    sequence = ['pending', 'scanned', 'confirmed']
    const { onClose } = renderDialog()

    fireEvent.click(screen.getByRole('button', { name: /国内版/ }))
    await screen.findByTestId('login-qr')

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(await screen.findByText(/已添加账号/)).toBeInTheDocument()
    expect(screen.queryByText(/token/i)).not.toBeInTheDocument()
  })

  it('过期后可以重新获取二维码', async () => {
    sequence = ['expired']
    renderDialog()

    fireEvent.click(screen.getByRole('button', { name: /国内版/ }))

    const retry = await screen.findByTestId('login-retry')
    expect(screen.getByText('二维码已过期，请重新获取')).toBeInTheDocument()

    sequence = ['pending']
    pollIndex = 0
    fireEvent.click(retry)

    await waitFor(() => expect(mocks.startLogin).toHaveBeenCalledTimes(2))
    expect(await screen.findByText('等待扫码')).toBeInTheDocument()
  })

  it('关闭弹窗会取消未完成的 flow', async () => {
    sequence = ['pending']
    const { onClose } = renderDialog()

    fireEvent.click(screen.getByRole('button', { name: /国内版/ }))
    await screen.findByTestId('login-qr')

    fireEvent.click(screen.getByTestId('login-cancel'))

    await waitFor(() => expect(mocks.cancelLogin).toHaveBeenCalledWith('flow_1'))
    expect(onClose).toHaveBeenCalled()
  })

  it('启动失败时给出错误与重试入口', async () => {
    mocks.startLogin.mockRejectedValueOnce(new Error('上游超时'))
    renderDialog()

    fireEvent.click(screen.getByRole('button', { name: /国内版/ }))

    expect(await screen.findByTestId('login-failed')).toBeInTheDocument()
    expect(screen.getByText('上游超时')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /重试（国内版）/ })).toBeInTheDocument()
  })
})
