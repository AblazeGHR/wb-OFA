import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { ReactNode } from 'react'
import AccountsPage from './AccountsPage'
import ClientsPage from './ClientsPage'
import SessionsPage from './SessionsPage'
import { ToastProvider } from '../ui/toast'
import { resetMock } from '../../lib/mock'

function renderPage(node: ReactNode) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>{node}</ToastProvider>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
  document.documentElement.classList.add('night')
})

afterEach(() => {
  document.documentElement.classList.remove('night')
})

/** 夜晚主题覆盖新页面的最小校验：结构里必须带 dark: 变体，避免新增页面漏适配。 */
describe('夜晚主题 · 新页面', () => {
  it('本机页卡片使用深色背景/边框/文字类', async () => {
    renderPage(<ClientsPage />)

    await screen.findByTestId('client-card-workbuddy')
    const html = document.body.innerHTML
    expect(html).toContain('dark:bg-slate-900')
    expect(html).toContain('dark:border-slate-800')
    expect(html).toContain('dark:text-slate-100')
  })

  it('会话页表格使用深色背景与边框类', async () => {
    resetMock({ enabled: true, latencyMs: 0, sessionIds: { workbuddy: ['s1'] } })
    renderPage(<SessionsPage />)

    await screen.findByTestId('session-row-s1')
    const html = document.body.innerHTML
    expect(html).toContain('dark:bg-slate-900')
    expect(html).toContain('dark:border-slate-800')
    expect(html).toContain('dark:text-slate-100')
  })
})

describe('夜晚主题 · 账号页', () => {
  it('卡片、网格与操作按钮都带深色类', async () => {
    renderPage(<AccountsPage />)

    await screen.findByTestId('account-card-acc_mock_cn_01')
    const html = document.body.innerHTML
    expect(html).toContain('dark:bg-slate-900')
    expect(html).toContain('dark:border-slate-800')
    expect(html).toContain('dark:text-slate-100')
    expect(screen.getByTestId('accounts-cards').className).toContain('lg:grid-cols-2')
  })
})
