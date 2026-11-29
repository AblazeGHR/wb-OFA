import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { ReactNode } from 'react'
import AccountsPage from './AccountsPage'
import ClientsPage from './ClientsPage'
import SessionsPage from './SessionsPage'
import SettingsPage from './SettingsPage'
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

function expectDarkClasses(element: Element, classes: string[]) {
  for (const className of classes) {
    expect(element.className).toContain(className)
  }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
  document.documentElement.classList.add('night')
})

afterEach(() => {
  document.documentElement.classList.remove('night')
})

/** 夜晚主题覆盖：对具体元素断言 dark: 变体，避免整页 innerHTML 子串误判。 */
describe('夜晚主题 · 新页面', () => {
  it('本机页卡片使用深色背景/边框/文字类', async () => {
    renderPage(<ClientsPage />)

    const card = await screen.findByTestId('client-card-workbuddy')
    expectDarkClasses(card, ['dark:bg-slate-900', 'dark:border-slate-800'])
    expectDarkClasses(screen.getByRole('heading', { name: 'WorkBuddy 桌面端' }), [
      'dark:text-slate-100',
    ])
  })

  it('会话页表格使用深色背景与边框类', async () => {
    resetMock({ enabled: true, latencyMs: 0, sessionIds: { workbuddy: ['s1'] } })
    renderPage(<SessionsPage />)

    const table = await screen.findByRole('table', { name: '会话列表' })
    expectDarkClasses(table, ['dark:bg-slate-900', 'dark:border-slate-800'])
    expectDarkClasses(screen.getByTestId('session-open-s1'), ['dark:text-slate-100'])
  })
})

describe('夜晚主题 · 账号页', () => {
  it('卡片与操作按钮带深色类，网格保持双列', async () => {
    expect(document.documentElement).toHaveClass('night')
    renderPage(<AccountsPage />)

    const card = await screen.findByTestId('account-card-acc_mock_cn_01')
    expectDarkClasses(card, ['dark:bg-slate-900', 'dark:border-slate-800'])
    expectDarkClasses(screen.getByRole('heading', { name: 'Ablaze' }), ['dark:text-slate-100'])
    expectDarkClasses(screen.getByTestId('switch-global'), ['dark:border-slate-800'])
    expect(screen.getByTestId('accounts-cards').className).toContain('lg:grid-cols-2')
  })
})

describe('夜晚主题 · 设置页', () => {
  it('自动刷新积分输入框使用深色输入样式', async () => {
    renderPage(<SettingsPage />)

    const input = await screen.findByTestId('settings-auto-refresh')
    expectDarkClasses(input, ['dark:bg-slate-950', 'dark:text-slate-100', 'dark:border-slate-700'])
  })

  it('开机自启区沿用深色卡片样式', async () => {
    renderPage(<SettingsPage />)

    const section = await screen.findByTestId('autostart-section')
    expectDarkClasses(section, ['dark:bg-slate-900', 'dark:border-slate-800'])
  })
})
