import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SettingsPage from './SettingsPage'
import { ToastProvider } from '../ui/toast'
import { ApiError, api } from '../../lib/api'
import { mockRequests, mockSettings, resetMock } from '../../lib/mock'

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <SettingsPage />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

async function addTime(kind: 'checkin' | 'keepalive' | 'active', value: string) {
  fireEvent.change(screen.getByTestId(`schedule-input-${kind}`), { target: { value } })
  fireEvent.click(screen.getByTestId(`schedule-add-${kind}`))
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

describe('设置页 · 加载', () => {
  it('展示三组调度开关、HH:MM 时刻与两段秒数', async () => {
    renderPage()

    const checkinCard = await screen.findByTestId('schedule-checkin')
    expect(within(checkinCard).getByText('09:00')).toBeInTheDocument()
    expect(screen.getByTestId('schedule-switch-checkin')).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('schedule-switch-keepalive')).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('schedule-switch-active')).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByTestId('settings-cache-ttl')).toHaveValue(60)
    expect(screen.getByTestId('settings-stale-sec')).toHaveValue(300)
    expect(screen.getByTestId('settings-save')).toBeDisabled()
  })
})

describe('设置页 · 保存', () => {
  it('只提交改动的调度组', async () => {
    renderPage()
    await screen.findByTestId('schedule-active')

    fireEvent.click(screen.getByTestId('schedule-switch-active'))
    await addTime('active', '07:00')

    expect(await screen.findByText('07:00')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('settings-save'))

    await waitFor(() => {
      expect(mockSettings().scheduler.active).toEqual({ enabled: true, times: ['07:00', '10:00'] })
    })

    const puts = mockRequests().filter((request) => request.method === 'PUT')
    expect(puts).toHaveLength(1)
    expect(puts[0].body).toEqual({
      scheduler: { active: { enabled: true, times: ['07:00', '10:00'] } },
    })
    // 未改动的段保持原值
    expect(mockSettings().scheduler.checkin).toEqual({ enabled: true, times: ['09:00'] })
    expect(mockSettings().credits).toEqual({ cacheTtlSec: 60, staleSec: 300 })
    await waitFor(() => expect(screen.getByTestId('settings-save')).toBeDisabled())
  })

  it('秒数改动只提交 credits 里变化的字段', async () => {
    renderPage()
    const ttl = await screen.findByTestId('settings-cache-ttl')

    fireEvent.change(ttl, { target: { value: '120' } })
    fireEvent.click(screen.getByTestId('settings-save'))

    await waitFor(() => expect(mockSettings().credits).toEqual({ cacheTtlSec: 120, staleSec: 300 }))
    const puts = mockRequests().filter((request) => request.method === 'PUT')
    expect(puts[0].body).toEqual({ credits: { cacheTtlSec: 120 } })
  })
})

describe('设置页 · 校验', () => {
  it('非法时刻即时报错并禁用添加与保存', async () => {
    renderPage()
    await screen.findByTestId('schedule-active')

    fireEvent.click(screen.getByTestId('schedule-switch-active'))
    fireEvent.change(screen.getByTestId('schedule-input-active'), { target: { value: '24:00' } })

    expect(await screen.findByText('小时需在 0-23 之间')).toBeInTheDocument()
    expect(screen.getByTestId('schedule-add-active')).toBeDisabled()
    expect(screen.getByTestId('schedule-input-active')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByTestId('settings-save')).toBeDisabled()
  })

  it('每组超过 6 个时刻后禁止继续添加', async () => {
    renderPage()
    await screen.findByTestId('schedule-checkin')

    for (const value of ['01:00', '02:00', '03:00', '04:00', '05:00']) {
      await addTime('checkin', value)
    }

    expect(await screen.findByText('已达每组上限 6 个时刻')).toBeInTheDocument()
    expect(screen.getByTestId('schedule-add-checkin')).toBeDisabled()
  })

  it('开启却没有时刻时阻止保存', async () => {
    renderPage()
    await screen.findByTestId('schedule-checkin')

    fireEvent.click(screen.getByLabelText('移除 签到 09:00'))

    expect(await screen.findByTestId('settings-problems')).toHaveTextContent(
      '签到已开启，但还没有设置时刻',
    )
    expect(screen.getByTestId('settings-save')).toBeDisabled()
  })

  it('秒数越界提示范围且不能保存', async () => {
    renderPage()
    const ttl = await screen.findByTestId('settings-cache-ttl')

    fireEvent.change(ttl, { target: { value: '0' } })

    expect(await screen.findByText('不能小于 1 秒')).toBeInTheDocument()
    expect(screen.getByTestId('settings-save')).toBeDisabled()
  })
})

describe('设置页 · 保存失败', () => {
  it('展示后端返回的错误信息，并可重试', async () => {
    vi.spyOn(api, 'updateSettings').mockRejectedValueOnce(
      new ApiError(422, 'invalid_request', '设置不合法'),
    )
    renderPage()
    await screen.findByTestId('schedule-active')

    fireEvent.click(screen.getByTestId('schedule-switch-active'))
    fireEvent.click(screen.getByTestId('settings-save'))

    expect(await screen.findByTestId('settings-save-error')).toHaveTextContent(
      '保存失败：设置不合法',
    )
    expect(screen.getByTestId('settings-save')).toBeEnabled()
  })
})

describe('设置页 · 外观', () => {
  it('三态选择写入 localStorage 并立即应用', async () => {
    renderPage()
    const night = await screen.findByTestId('theme-option-night')

    fireEvent.click(night)
    expect(localStorage.getItem('ofa.theme')).toBe('night')
    expect(document.documentElement.classList.contains('night')).toBe(true)

    fireEvent.click(screen.getByTestId('theme-option-light'))
    expect(localStorage.getItem('ofa.theme')).toBe('light')
    expect(document.documentElement.classList.contains('night')).toBe(false)

    fireEvent.click(screen.getByTestId('theme-option-system'))
    expect(localStorage.getItem('ofa.theme')).toBe('system')
  })
})
