import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { SwitchDialog } from './SwitchDialog'
import { ToastProvider } from '../../app/ui/toast'
import { ApiError, api } from '../../lib/api'
import { mockRequests, resetMock } from '../../lib/mock'
import type { Job } from '../../lib/types'

/** 账号列表异步到达：等 options 出现再断言/提交。 */
async function waitForAccounts() {
  const select = (await screen.findByTestId('switch-account')) as HTMLSelectElement
  await waitFor(() => expect(select.options.length).toBeGreaterThan(0))
  return select
}

function renderDialog() {
  const onClose = vi.fn()
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <SwitchDialog open accountId="acc_mock_ai_01" target="cli" onClose={onClose} />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { onClose }
}

function failedJob(error: Job['error']): Job {
  return {
    id: 'job_switch',
    type: 'switch.run',
    status: 'error',
    progress: 40,
    total: 100,
    message: '失败',
    result: {},
    error,
    createdAt: '2026-11-26T00:00:00+08:00',
    updatedAt: '2026-11-26T00:00:01+08:00',
  }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

describe('切号弹窗 · 预填', () => {
  it('按入口预填账号与目标', async () => {
    renderDialog()

    const select = await waitForAccounts()
    expect(select.value).toBe('acc_mock_ai_01')
    expect(screen.getByTestId('switch-target')).toHaveValue('cli')
  })
})

describe('切号弹窗 · 错误文案', () => {
  it('409 提示同一时刻只允许一个切号', async () => {
    vi.spyOn(api, 'switchAccount').mockRejectedValueOnce(
      new ApiError(409, 'switch_in_progress', '已有切换任务在执行'),
    )
    renderDialog()
    await waitForAccounts()

    fireEvent.click(screen.getByTestId('switch-submit'))

    expect(await screen.findByTestId('switch-error')).toHaveTextContent('同一时刻只允许一个切号')
    // 失败后可以重试
    expect(screen.getByTestId('switch-submit')).toBeEnabled()
  })

  it('503 提示 sidecar 未运行', async () => {
    vi.spyOn(api, 'switchAccount').mockRejectedValueOnce(
      new ApiError(503, 'sidecar_unavailable', 'down'),
    )
    renderDialog()
    await waitForAccounts()

    fireEvent.click(screen.getByTestId('switch-submit'))

    expect(await screen.findByTestId('switch-error')).toHaveTextContent('sidecar 未运行')
  })

  it('任务终态超时时展示明确文案', async () => {
    vi.spyOn(api, 'switchAccount').mockResolvedValueOnce({ jobId: 'job_switch' })
    vi.spyOn(api, 'getJob').mockResolvedValueOnce(
      failedJob({ code: 'switch_timeout', message: '切号超过 90s 未完成' }),
    )
    renderDialog()
    await waitForAccounts()

    fireEvent.click(screen.getByTestId('switch-submit'))

    expect(await screen.findByTestId('switch-job-error', {}, { timeout: 6_000 })).toHaveTextContent(
      '切号超时',
    )
  })
})

describe('切号弹窗 · 选项', () => {
  it('可勾选同时复制会话并在请求体里透传', async () => {
    renderDialog()
    await waitForAccounts()

    fireEvent.click(screen.getByTestId('switch-copy-sessions'))
    fireEvent.click(screen.getByTestId('switch-submit'))

    await waitFor(() => {
      const posts = mockRequests().filter(
        (request) => request.method === 'POST' && request.path === '/api/switch',
      )
      expect(posts).toHaveLength(1)
      expect(posts[0].body).toMatchObject({
        target: 'cli',
        accountId: 'acc_mock_ai_01',
        options: { restart: true, copySessions: true },
      })
    })
  })
})
