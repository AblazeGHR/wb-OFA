import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mockAccounts, resetMock } from '../../lib/mock'
import { AccountTable } from './AccountTable'

function renderTable() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <AccountTable accounts={mockAccounts()} onDelete={vi.fn()} onExport={vi.fn()} />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0, pollIntervalMs: 20 })
})

describe('账号表格 · 积分包', () => {
  it('积分列的积分包数量可点击，打开全部积分包弹窗', () => {
    renderTable()

    const card = mockAccounts()[0]
    const trigger = screen.getByTestId(`open-packages-${card.id}`)
    expect(trigger).toHaveTextContent('4 个积分包')

    fireEvent.click(trigger)
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText('全部积分包')).toBeInTheDocument()
    expect(within(dialog).getByText(`${card.nickname} · 共 4 个积分包`)).toBeInTheDocument()
    expect(within(dialog).getAllByTestId(/^credit-package-dialog-/)).toHaveLength(4)
  })
})
