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
    expect(mockSettings().credits).toEqual({ cacheTtlSec: 60, staleSec: 300, autoRefreshMinutes: 0 })
    await waitFor(() => expect(screen.getByTestId('settings-save')).toBeDisabled())
  })

  it('秒数改动只提交 credits 里变化的字段', async () => {
    renderPage()
    const ttl = await screen.findByTestId('settings-cache-ttl')

    fireEvent.change(ttl, { target: { value: '120' } })
    fireEvent.click(screen.getByTestId('settings-save'))

    await waitFor(() => expect(mockSettings().credits).toEqual({ cacheTtlSec: 120, staleSec: 300, autoRefreshMinutes: 0 }))
    const puts = mockRequests().filter((request) => request.method === 'PUT')
    expect(puts[0].body).toEqual({ credits: { cacheTtlSec: 120 } })
  })

  it('自动刷新默认 0（关闭）', async () => {
    renderPage()
    const input = await screen.findByTestId('settings-auto-refresh')

    expect(input).toHaveValue(0)
    expect(screen.getByText(/0 = 关闭；开启后每 N 分钟自动刷新全部账号积分/)).toBeInTheDocument()
  })

  it('自动刷新改为 30 只提交 credits.autoRefreshMinutes', async () => {
    renderPage()
    const input = await screen.findByTestId('settings-auto-refresh')

    fireEvent.change(input, { target: { value: '30' } })
    fireEvent.click(screen.getByTestId('settings-save'))

    await waitFor(() =>
      expect(mockSettings().credits).toEqual({
        cacheTtlSec: 60,
        staleSec: 300,
        autoRefreshMinutes: 30,
      }),
    )
    const puts = mockRequests().filter((request) => request.method === 'PUT')
    expect(puts[0].body).toEqual({ credits: { autoRefreshMinutes: 30 } })
  })

  it('自动刷新越界/小数/空值时提示并禁用保存', async () => {
    renderPage()
    const input = await screen.findByTestId('settings-auto-refresh')
    const save = screen.getByTestId('settings-save')

    fireEvent.change(input, { target: { value: '1441' } })
    expect(await screen.findByText('不能大于 1440 分钟（24 小时）')).toBeInTheDocument()
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(save).toBeDisabled()

    fireEvent.change(input, { target: { value: '1.5' } })
    expect(await screen.findByText('只能是非负整数分钟')).toBeInTheDocument()
    expect(save).toBeDisabled()

    fireEvent.change(input, { target: { value: '' } })
    expect(await screen.findByText('请输入分钟数（0 = 关闭）')).toBeInTheDocument()
    expect(save).toBeDisabled()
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

  it('最后一个时刻不可移除（后端要求 times 非空）', async () => {
    renderPage()
    await screen.findByTestId('schedule-checkin')

    const removeLast = screen.getByLabelText('移除 签到 09:00')
    expect(removeLast).toBeDisabled()

    // 加一个时刻后就可以移除其中一个，但仍不能清空
    await addTime('checkin', '21:00')
    expect(screen.getByLabelText('移除 签到 09:00')).toBeEnabled()
    fireEvent.click(screen.getByLabelText('移除 签到 09:00'))
    expect(screen.getByLabelText('移除 签到 21:00')).toBeDisabled()
  })

  it('秒数越界提示范围且不能保存', async () => {
    renderPage()
    const ttl = await screen.findByTestId('settings-cache-ttl')
    const stale = screen.getByTestId('settings-stale-sec')

    fireEvent.change(ttl, { target: { value: '3601' } })
    expect(await screen.findByText('不能大于 3600 秒（24 小时）')).toBeInTheDocument()
    expect(screen.getByTestId('settings-save')).toBeDisabled()

    // 过期阈值下限是 60 秒
    fireEvent.change(ttl, { target: { value: '60' } })
    fireEvent.change(stale, { target: { value: '30' } })
    expect(await screen.findByText('不能小于 60 秒')).toBeInTheDocument()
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

describe('设置页 · 401', () => {
  it('缺少管理端 token 时给出输入框，保存后不再回显', async () => {
    vi.spyOn(api, 'updateSettings').mockRejectedValueOnce(
      new ApiError(401, 'unauthorized', '管理员 token 无效或缺失'),
    )
    renderPage()
    await screen.findByTestId('schedule-active')

    fireEvent.click(screen.getByTestId('schedule-switch-active'))
    fireEvent.click(screen.getByTestId('settings-save'))

    expect(await screen.findByTestId('settings-save-error')).toHaveTextContent(
      '管理员 token 无效或缺失',
    )
    expect(screen.getByTestId('admin-token-prompt')).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('admin-token-input'), {
      target: { value: 'e2e-admin-token' },
    })
    fireEvent.click(screen.getByTestId('admin-token-save'))

    expect(sessionStorage.getItem('ofa.adminToken')).toBe('e2e-admin-token')
    // 输入框提交后清空，界面不出现明文
    expect(screen.getByTestId('admin-token-input')).toHaveValue('')
    expect(document.body.textContent ?? '').not.toContain('e2e-admin-token')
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
