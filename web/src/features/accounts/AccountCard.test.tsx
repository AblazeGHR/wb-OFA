import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Account, ClientProbe } from '../../lib/types'
import { mockAccounts, mockRequests, resetMock } from '../../lib/mock'
import { ToastProvider } from '../../app/ui/toast'
import { AccountCard, type AccountCardProps } from './AccountCard'

function probesFor(activeAccountId = 'acc_mock_cn_01'): ClientProbe[] {
  return [
    {
      target: 'workbuddy',
      installed: true,
      running: true,
      runningKnown: true,
      accountId: activeAccountId,
      accountIds: [activeAccountId],
      version: '5.5.3',
      supported: true,
    },
    {
      target: 'ide',
      installed: true,
      running: true,
      runningKnown: true,
      accountId: null,
      accountIds: [],
      version: '1.2.0',
      supported: true,
    },
    {
      target: 'cli',
      installed: true,
      running: false,
      runningKnown: true,
      accountId: null,
      accountIds: [],
      version: '0.9.4',
      supported: true,
    },
    {
      target: 'vscode',
      installed: false,
      running: false,
      runningKnown: true,
      accountId: null,
      accountIds: [],
      version: null,
      supported: true,
    },
    {
      target: 'jetbrains',
      installed: true,
      running: false,
      runningKnown: false,
      accountId: null,
      accountIds: [],
      version: null,
      supported: false,
    },
  ]
}

function renderCard(overrides: Partial<AccountCardProps> = {}) {
  const account = overrides.account ?? mockAccounts()[0]
  const props: AccountCardProps = {
    account,
    probes: probesFor(),
    switchBusy: false,
    switchingTarget: null,
    onDirectSwitch: vi.fn(),
    onDelete: vi.fn(),
    onSwitch: vi.fn(),
    ...overrides,
  }
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  const view = render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <AccountCard {...props} />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { account, props, queryClient, ...view }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0, pollIntervalMs: 20 })
})

describe('账号卡片 · 布局与积分包', () => {
  it('展示昵称、状态、大号积分、积分包数与 HH:MM 更新时间', () => {
    renderCard()

    const card = screen.getByTestId('account-card-acc_mock_cn_01')
    expect(within(card).getByText('Ablaze')).toBeInTheDocument()
    expect(within(card).getByText('国内版')).toBeInTheDocument()
    expect(within(card).getByText('正常')).toBeInTheDocument()
    expect(within(card).getByTestId('credits-total')).toHaveTextContent('1,234')
    expect(within(card).getByText('4 个积分包')).toBeInTheDocument()
    expect(within(card).getByText(/^\d{2}:\d{2} 更新$/)).toBeInTheDocument()
  })

  it('最近到期的前 2 个积分包按到期升序', () => {
    renderCard()

    const card = screen.getByTestId('account-card-acc_mock_cn_01')
    const first = within(card).getByTestId('credit-package-0')
    const second = within(card).getByTestId('credit-package-1')
    expect(first).toHaveTextContent('661.61 积分')
    expect(first).toHaveTextContent('版本基础用量')
    expect(second).toHaveTextContent('300 积分')
    expect(second).toHaveTextContent('版本赠送用量')
    expect(within(card).queryByTestId('credit-package-2')).not.toBeInTheDocument()
  })

  it('积分包进度条按 remaining/capacity 计算并夹在 0..100', () => {
    renderCard()

    const first = screen.getByTestId('credit-package-0')
    const second = screen.getByTestId('credit-package-1')
    expect(within(first).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '100')
    expect(within(second).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '36')
  })

  it('临期包使用 amber 到期时间与进度条', () => {
    renderCard()

    const first = screen.getByTestId('credit-package-0')
    expect(first).toHaveAttribute('data-state', 'expiring')
    expect(within(first).getByText(/\d{2}-\d{2} \d{2}:\d{2}/)).toHaveClass('text-amber-600')
  })

  it('积分包行与 tooltip 显示已用积分', () => {
    const base = mockAccounts()[0]
    const account: Account = {
      ...base,
      credits: {
        ...base.credits!,
        packages: [
          {
            remaining: 60,
            capacity: 100,
            used: 45,
            expireAt: null,
            label: '显式已用包',
            status: 0,
          },
        ],
      },
    }
    renderCard({ account })

    const row = screen.getByTestId('credit-package-0')
    expect(row).toHaveTextContent('已用 45')
    expect(row.getAttribute('title')).toContain('已用 45')
  })

  it('长期有效的积分包显示长期有效', () => {
    const base = mockAccounts()[0]
    const account: Account = {
      ...base,
      credits: {
        ...base.credits!,
        remaining: 10,
        packages: [
          { remaining: 10, capacity: 20, expireAt: null, label: '长期包', status: 'active' },
        ],
      },
    }
    renderCard({ account })

    const row = screen.getByTestId('credit-package-0')
    expect(row).toHaveTextContent('长期有效')
    expect(row).toHaveAttribute('data-state', 'active')
    // 只有 1 个包也允许查看全部（含已到期/已用完明细）
    expect(screen.getByTestId('open-packages')).toBeInTheDocument()
  })

  it('积分未查询时显示未查询与刷新入口', async () => {
    renderCard({ account: mockAccounts()[2] })

    const card = screen.getByTestId('account-card-acc_mock_cn_02')
    expect(within(card).getByText('未查询')).toBeInTheDocument()
    expect(within(card).getByText('积分尚未查询')).toBeInTheDocument()

    fireEvent.click(within(card).getByTestId('credits-empty-refresh-acc_mock_cn_02'))
    await waitFor(() =>
      expect(
        mockRequests().some(
          (request) =>
            request.method === 'POST' &&
            request.path === '/api/accounts/acc_mock_cn_02/credits/refresh',
        ),
      ).toBe(true),
    )
  })

  it('刷新失败显示更新失败，stale 显示已过期', () => {
    const base = mockAccounts()[0]
    const errored: Account = {
      ...base,
      credits: { ...base.credits!, error: 'upstream_timeout' },
    }
    const view = renderCard({ account: errored })
    expect(within(view.container).getByText('更新失败')).toBeInTheDocument()
    view.unmount()

    const stale = mockAccounts()[1]
    renderCard({ account: stale })
    expect(screen.getAllByText(/已过期/).length).toBeGreaterThan(0)
  })

  it('超过 2 个积分包时可以打开弹窗查看全部（含已到期项）', () => {
    renderCard()

    fireEvent.click(screen.getByTestId('open-packages'))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText('全部积分包')).toBeInTheDocument()
    expect(within(dialog).getAllByTestId(/^credit-package-dialog-/)).toHaveLength(4)

    const stale = mockAccounts()[1]
    expect(stale.credits?.packages?.some((pkg) => pkg.status === 'expired')).toBe(true)
  })

  it('Nova 的全部积分包弹窗包含已到期条目', () => {
    renderCard({ account: mockAccounts()[1], probes: probesFor('acc_mock_ai_01') })

    fireEvent.click(screen.getByTestId('open-packages'))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getAllByTestId(/^credit-package-dialog-/)).toHaveLength(4)
    expect(within(dialog).getByText('已到期')).toBeInTheDocument()
  })
})

describe('账号卡片 · 客户端图标', () => {
  it('渲染五端图标，当前端高亮且运行中有状态点', () => {
    const { account } = renderCard()
    const card = screen.getByTestId(`account-card-${account.id}`)

    expect(within(card).getAllByTestId(/^client-mark-/)).toHaveLength(5)

    const workbuddy = within(card).getByTestId('client-mark-workbuddy')
    expect(workbuddy).toHaveAttribute('data-active', 'true')
    expect(workbuddy).toHaveAttribute('aria-pressed', 'true')
    expect(workbuddy).toHaveAttribute('data-running', 'true')

    const ide = within(card).getByTestId('client-mark-ide')
    expect(ide).not.toHaveAttribute('data-active')
    expect(ide).toHaveAttribute('data-running', 'true')

    const vscode = within(card).getByTestId('client-mark-vscode')
    expect(vscode).toBeDisabled()
    expect(vscode).toHaveAttribute('data-running', 'false')

    const jetbrains = within(card).getByTestId('client-mark-jetbrains')
    expect(jetbrains).toBeDisabled()
    expect(jetbrains).toHaveAttribute('title', expect.stringContaining('当前平台不支持'))
  })

  it('当前端可点击并打开退出确认，非当前端仍走切号回调', () => {
    const onDirectSwitch = vi.fn()
    renderCard({ onDirectSwitch })

    const workbuddy = screen.getByTestId('client-mark-workbuddy')
    expect(workbuddy).toBeEnabled()
    expect(workbuddy).toHaveAttribute('title', '点击退出 WorkBuddy 桌面端 登录')
    fireEvent.click(workbuddy)
    expect(onDirectSwitch).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toHaveTextContent('退出 WorkBuddy 桌面端 登录？')
  })

  it('非当前端仍触发切号回调，不调用退出接口', () => {
    const onDirectSwitch = vi.fn()
    renderCard({ onDirectSwitch })

    fireEvent.click(screen.getByTestId('client-mark-ide'))

    expect(onDirectSwitch).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'acc_mock_cn_01' }),
      'ide',
    )
    expect(
      mockRequests().filter((request) => request.path === '/api/clients/logout'),
    ).toHaveLength(0)
  })

  it('切号进行中全部图标禁用，只有目标端显示 spinner', () => {
    renderCard({ switchBusy: true, switchingTarget: 'cli' })

    expect(screen.getByTestId('client-mark-workbuddy')).toBeDisabled()
    expect(screen.getByTestId('client-mark-cli')).toBeDisabled()
    expect(screen.getByTestId('client-mark-cli')).toHaveAttribute('data-busy', 'true')
    expect(screen.getByTestId('client-mark-ide')).toBeDisabled()
    expect(screen.getByTestId('client-mark-ide')).not.toHaveAttribute('data-busy')
  })

  it('底部不再放切换按钮，切换入口收进更多菜单', () => {
    const onSwitch = vi.fn()
    const onDelete = vi.fn()
    renderCard({ onSwitch, onDelete })

    expect(screen.queryByTestId('switch-acc_mock_cn_01')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('account-menu-acc_mock_cn_01'))
    fireEvent.click(screen.getByTestId('menu-switch-acc_mock_cn_01'))
    expect(onSwitch).toHaveBeenCalledTimes(1)

    expect(screen.getByTestId('checkin-acc_mock_cn_01')).toBeInTheDocument()

    fireEvent.click(screen.getByLabelText('删除 Ablaze'))
    expect(onDelete).toHaveBeenCalledTimes(1)
  })
})

describe('账号卡片 · 签到状态与当前客户端', () => {
  it('今日已签到显示绿色徽标，签到按钮不可再点', () => {
    const account: Account = { ...mockAccounts()[0], checkedInToday: true }
    renderCard({ account })

    expect(screen.getByTestId('checked-in-acc_mock_cn_01')).toHaveTextContent('今日已签到')
    expect(screen.getByTestId('checkin-acc_mock_cn_01')).toHaveAttribute('data-checked-in', 'true')
    expect(screen.getByTestId('checkin-acc_mock_cn_01')).toBeDisabled()

    fireEvent.click(screen.getByTestId('account-menu-acc_mock_cn_01'))
    expect(screen.getByTestId('menu-switch-acc_mock_cn_01')).toBeInTheDocument()
    expect(screen.queryByText('立即签到')).not.toBeInTheDocument()
  })

  it('未签到不显示今日徽标', () => {
    const account: Account = { ...mockAccounts()[2], checkedInToday: false }
    renderCard({ account })

    expect(screen.queryByTestId('checked-in-acc_mock_cn_02')).not.toBeInTheDocument()
    expect(screen.getByTestId('checkin-acc_mock_cn_02')).toHaveAttribute('data-checked-in', 'false')
  })

  it('当前账号的客户端图标用绿色描边、淡绿底与绿色勾角标', () => {
    renderCard()

    const active = screen.getByTestId('client-mark-workbuddy')
    expect(active).toHaveAttribute('data-active', 'true')
    expect(active.className).toContain('border-emerald-500/45')
    expect(active.className).toContain('bg-emerald-500/15')
    const badge = Array.from(active.querySelectorAll('span')).find((node) =>
      node.className.includes('bg-emerald-500'),
    )
    expect(badge).toBeTruthy()
  })

  it('使用 wb-switch 的官方图标资源（图片而不是自绘通用图标）', () => {
    renderCard()

    const workbuddy = screen.getByTestId('client-mark-workbuddy')
    const image = workbuddy.querySelector('img')
    expect(image).toBeTruthy()
    expect(image?.getAttribute('src')).toContain('workbuddy-official-icon')

    const ide = screen.getByTestId('client-mark-ide').querySelector('img')
    expect(ide?.getAttribute('src')).toContain('codebuddy-cn-ide-icon')
  })
})

describe('账号卡片 · 模型限额', () => {
  const now = Date.now()

  it('多个受限模型显示数量角标与按时间升序的 tooltip', () => {
    renderCard({
      rateLimits: [
        { model: 'slow-model', resetAt: now + 2 * 3_600_000 },
        { model: 'soon-model', resetAt: now + 10 * 60_000 },
        { model: 'gone-model', resetAt: now - 60_000 },
      ],
    })

    expect(screen.getByTestId('rate-limit-count')).toHaveTextContent('2')
    expect(screen.queryByTestId('rate-limit-model')).not.toBeInTheDocument()
    const lines = within(screen.getByTestId('rate-limit-tooltip')).getAllByText(/后恢复/)
    expect(lines[0]).toHaveTextContent('soon-model')
    expect(lines[1]).toHaveTextContent('slow-model')
  })

  it('单个受限模型显示模型名而不是数量', () => {
    renderCard({ rateLimits: [{ model: 'only-model', resetAt: now + 5 * 60_000 }] })

    expect(screen.getByTestId('rate-limit-chip')).toBeInTheDocument()
    expect(screen.getByTestId('rate-limit-model')).toHaveTextContent('only-model')
    expect(screen.queryByTestId('rate-limit-count')).not.toBeInTheDocument()
  })

  it('长模型名限制宽度并截断', () => {
    renderCard({
      rateLimits: [
        {
          model: 'a-very-long-model-name-that-should-be-truncated-in-the-chip',
          resetAt: now + 5 * 60_000,
        },
      ],
    })

    const model = screen.getByTestId('rate-limit-model')
    expect(model.className).toContain('max-w-[96px]')
    expect(model.className).toContain('truncate')
  })

  it('模型名为空时显示未知模型', () => {
    renderCard({ rateLimits: [{ model: null, resetAt: now + 5 * 60_000 }] })

    expect(screen.getByTestId('rate-limit-model')).toHaveTextContent('未知模型')
  })

  it('恢复时间未知（resetAt=0）仍显示 chip 与模型名', () => {
    renderCard({ rateLimits: [{ model: 'quota_token_limit', resetAt: 0 }] })

    expect(screen.getByTestId('rate-limit-chip')).toBeInTheDocument()
    expect(screen.getByTestId('rate-limit-model')).toHaveTextContent('quota_token_limit')
    const tooltip = screen.getByTestId('rate-limit-tooltip')
    expect(tooltip).toHaveTextContent('quota_token_limit · 恢复时间未知')
    expect(tooltip).not.toHaveTextContent('1970')
  })

  it('全部恢复后 chip 自动消失', () => {
    renderCard({ rateLimits: [{ model: 'gone-model', resetAt: now - 60_000 }] })

    expect(screen.queryByTestId('rate-limit-chip')).not.toBeInTheDocument()
  })
})

describe('账号卡片 · accountIds 判据', () => {
  it('accountId 为 null 但 accountIds 命中时也高亮当前端', () => {
    const probes = probesFor('acc_mock_cn_01').map((probe) =>
      probe.target === 'workbuddy' ? { ...probe, accountId: null } : probe,
    )
    renderCard({ probes })

    const workbuddy = screen.getByTestId('client-mark-workbuddy')
    expect(workbuddy).toHaveAttribute('data-active', 'true')
    expect(workbuddy).toHaveAttribute('aria-pressed', 'true')
  })

  it('多个 accountIds 中包含当前账号即视为当前端', () => {
    const probes = probesFor('acc_mock_cn_01').map((probe) =>
      probe.target === 'ide'
        ? { ...probe, accountId: null, accountIds: ['acc_mock_ai_01', 'acc_mock_cn_01'] }
        : probe,
    )
    renderCard({ probes })

    expect(screen.getByTestId('client-mark-ide')).toHaveAttribute('data-active', 'true')
  })
})

function probesWithIdeActive(running = false) {
  return probesFor().map((probe) =>
    probe.target === 'ide'
      ? {
          ...probe,
          accountId: null,
          accountIds: ['acc_mock_cn_01'],
          running,
          runningKnown: true,
        }
      : { ...probe, accountId: null, accountIds: [] },
  )
}

describe('账号卡片 · 退出客户端登录', () => {
  it('弹窗展示账号与客户端，取消不发请求', async () => {
    renderCard()

    fireEvent.click(screen.getByTestId('client-mark-workbuddy'))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('只清除该应用保存在本机的登录态，不删除 OFA 账号。应用运行中需先退出。')
    expect(dialog).toHaveTextContent('Ablaze')
    expect(dialog).toHaveTextContent('WorkBuddy 桌面端')

    fireEvent.click(screen.getByTestId('logout-cancel'))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(
      mockRequests().filter((request) => request.path === '/api/clients/logout'),
    ).toHaveLength(0)
  })

  it('确认后 POST target + variant，成功 toast 并关闭弹窗', async () => {
    const probes = probesWithIdeActive()
    resetMock({ enabled: true, latencyMs: 0, pollIntervalMs: 20, clients: probes })
    renderCard({ probes })

    fireEvent.click(screen.getByTestId('client-mark-ide'))
    fireEvent.click(await screen.findByTestId('logout-confirm'))

    await waitFor(() => {
      const posts = mockRequests().filter(
        (request) => request.method === 'POST' && request.path === '/api/clients/logout',
      )
      expect(posts).toHaveLength(1)
      expect(posts[0].body).toEqual({ target: 'ide', variant: 'cn' })
    })
    expect(await screen.findByText('已退出 CodeBuddy IDE 登录')).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('409 client_running 在弹窗内提示先退出应用', async () => {
    const probes = probesWithIdeActive(true)
    resetMock({ enabled: true, latencyMs: 0, pollIntervalMs: 20, clients: probes })
    renderCard({ probes })

    fireEvent.click(screen.getByTestId('client-mark-ide'))
    fireEvent.click(await screen.findByTestId('logout-confirm'))

    expect(await screen.findByTestId('logout-error')).toHaveTextContent(
      '请先退出 CodeBuddy IDE 再试',
    )
    expect(screen.getByTestId('client-mark-ide')).toHaveAttribute('data-active', 'true')
  })
})
