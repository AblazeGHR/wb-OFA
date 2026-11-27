import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import { AutoRotateSection } from './AutoRotateSection'
import { ToastProvider } from '../../app/ui/toast'
import { mockRequests, resetMock } from '../../lib/mock'

function renderSection() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <AutoRotateSection />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

describe('自动轮换 · 设置', () => {
  it('加载默认值与轮换状态', async () => {
    renderSection()

    expect(await screen.findByTestId('rotate-enabled')).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByTestId('rotate-strategy')).toHaveValue('soonest')
    expect(screen.getByTestId('rotate-interval')).toHaveValue('30')
    expect(screen.getByTestId('rotate-switch-when-running')).toHaveAttribute('aria-checked', 'false')
    expect(await screen.findByTestId('rotate-status')).toHaveTextContent('从未运行')
  })

  it('保存只提交改动的 autoRotate 字段', async () => {
    renderSection()
    await screen.findByTestId('rotate-enabled')

    fireEvent.click(screen.getByTestId('rotate-enabled'))
    fireEvent.change(screen.getByTestId('rotate-strategy'), { target: { value: 'richest' } })
    fireEvent.change(screen.getByTestId('rotate-interval'), { target: { value: '60' } })
    fireEvent.click(screen.getByTestId('rotate-save'))

    await waitFor(() => {
      const puts = mockRequests().filter(
        (request) => request.method === 'PUT' && request.path === '/api/settings',
      )
      expect(puts).toHaveLength(1)
      expect(puts[0].body).toEqual({
        autoRotate: { enabled: true, strategy: 'richest', intervalMinutes: 60 },
      })
    })
  })

  it('开启“运行中也换号”只提交该字段', async () => {
    renderSection()
    await screen.findByTestId('rotate-switch-when-running')

    fireEvent.click(screen.getByTestId('rotate-switch-when-running'))
    fireEvent.click(screen.getByTestId('rotate-save'))

    await waitFor(() => {
      const puts = mockRequests().filter(
        (request) => request.method === 'PUT' && request.path === '/api/settings',
      )
      expect(puts).toHaveLength(1)
      expect(puts[0].body).toEqual({ autoRotate: { switchWhenRunning: true } })
    })
  })

  it('间隔越界时前端拦住', async () => {
    renderSection()
    await screen.findByTestId('rotate-interval')

    fireEvent.change(screen.getByTestId('rotate-interval'), { target: { value: '1' } })

    expect(await screen.findByTestId('rotate-problem')).toHaveTextContent('5..1440')
    expect(screen.getByTestId('rotate-save')).toBeDisabled()
    expect(
      mockRequests().filter(
        (request) => request.method === 'PUT' && request.path === '/api/settings',
      ),
    ).toHaveLength(0)
  })
})

describe('自动轮换 · 立即执行', () => {
  it('run-now 展示 job 进度，完成后状态刷新出上次运行时间', async () => {
    renderSection()
    await screen.findByTestId('rotate-run-now')

    fireEvent.click(screen.getByTestId('rotate-run-now'))

    expect(await screen.findByTestId('rotate-job')).toBeInTheDocument()
    await waitFor(
      () => {
        expect(screen.getByTestId('rotate-job').textContent).toContain('轮换完成')
      },
      { timeout: 12_000 },
    )
    await waitFor(
      () => {
        const status = screen.getByTestId('rotate-status')
        expect(status.textContent).not.toContain('从未运行')
      },
      { timeout: 12_000 },
    )
  })
})
