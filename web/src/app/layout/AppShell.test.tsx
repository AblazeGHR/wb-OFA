import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it } from 'vitest'
import { AppShell } from './AppShell'
import { NAV_ITEMS } from './nav'
import { resetMock } from '../../lib/mock'

function renderShell() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/accounts']}>
        <Routes>
          <Route element={<AppShell />}>
            <Route path="accounts" element={<div data-testid="page-accounts">账号页</div>} />
            <Route path="settings" element={<div data-testid="page-settings">设置页</div>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return { queryClient }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

describe('窄屏导航抽屉', () => {
  it('汉堡按钮打开带文字的侧栏，全部导航标签可读（390px 场景）', async () => {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 })
    renderShell()

    fireEvent.click(await screen.findByTestId('nav-open'))
    const drawer = screen.getByTestId('mobile-nav-drawer')

    expect(drawer).toHaveAttribute('role', 'dialog')
    for (const item of NAV_ITEMS) {
      const link = within(drawer).getByRole('link', { name: item.label })
      expect(link).toHaveTextContent(item.label)
      expect(link.className).not.toContain('hidden')
    }
  })

  it('点击遮罩关闭抽屉', async () => {
    renderShell()

    fireEvent.click(await screen.findByTestId('nav-open'))
    fireEvent.click(screen.getByTestId('mobile-nav-overlay'))

    await waitFor(() =>
      expect(screen.queryByTestId('mobile-nav-drawer')).not.toBeInTheDocument(),
    )
  })

  it('Esc 关闭抽屉', async () => {
    renderShell()

    fireEvent.click(await screen.findByTestId('nav-open'))
    fireEvent.keyDown(window, { key: 'Escape' })

    await waitFor(() =>
      expect(screen.queryByTestId('mobile-nav-drawer')).not.toBeInTheDocument(),
    )
  })

  it('路由切换后自动关闭抽屉', async () => {
    renderShell()

    fireEvent.click(await screen.findByTestId('nav-open'))
    const drawer = screen.getByTestId('mobile-nav-drawer')
    fireEvent.click(within(drawer).getByRole('link', { name: '设置' }))

    expect(await screen.findByTestId('page-settings')).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.queryByTestId('mobile-nav-drawer')).not.toBeInTheDocument(),
    )
  })

  it('Token 统计与网关统计使用不同图标', () => {
    const token = NAV_ITEMS.find((item) => item.to === '/token-stats')
    const stats = NAV_ITEMS.find((item) => item.to === '/stats')
    expect(token?.icon).toBeTruthy()
    expect(stats?.icon).toBeTruthy()
    expect(token?.icon).not.toBe(stats?.icon)
  })
})
