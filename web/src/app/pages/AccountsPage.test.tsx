import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AccountsPage from './AccountsPage'
import { ToastProvider } from '../ui/toast'
import { resetMock, mockAccounts, mockCheckinLogs, mockRequests } from '../../lib/mock'
import { ApiError, api } from '../../lib/api'

function renderAccountsPage({ allowFirstRefresh = false }: { allowFirstRefresh?: boolean } = {}) {
  // 默认跳过「首次打开自动刷新」，避免把每个用例都变成额外任务；单独用例显式打开。
  if (!allowFirstRefresh) sessionStorage.setItem('ofa.accounts.autoRefreshOnOpen', '1')
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <AccountsPage />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0, pollIntervalMs: 30 })
})

describe('账号页 · 空态', () => {
  it('没有账号时给出引导与禁用的批量刷新', async () => {
    resetMock({ enabled: true, latencyMs: 0, accounts: [] })
    renderAccountsPage()

    expect(await screen.findByTestId('accounts-empty')).toBeInTheDocument()
    expect(screen.getByText('还没有账号')).toBeInTheDocument()
    expect(screen.getByTestId('refresh-all')).toBeDisabled()
    expect(screen.getByTestId('add-account')).toBeEnabled()
  })
})

describe('账号页 · 首次打开自动刷新', () => {
  it('第一次打开页面自动触发一次全量积分刷新', async () => {
    renderAccountsPage({ allowFirstRefresh: true })

    await screen.findByTestId('account-card-acc_mock_cn_01')
    await waitFor(() => {
      const posts = mockRequests().filter(
        (request) => request.method === 'POST' && request.path === '/api/accounts/credits/refresh',
      )
      expect(posts).toHaveLength(1)
    })
  })
})

describe('账号页 · 有数据', () => {
  it('卡片展示昵称、版本、状态、积分与数据时间', async () => {
    renderAccountsPage()

    const fresh = await screen.findByTestId('account-card-acc_mock_cn_01')
    expect(within(fresh).getByText('Ablaze')).toBeInTheDocument()
    expect(within(fresh).getByText('国内版')).toBeInTheDocument()
    expect(within(fresh).getByText('正常')).toBeInTheDocument()
    expect(within(fresh).getByText('1,234')).toBeInTheDocument()
    expect(within(fresh).getByText('4 个积分包')).toBeInTheDocument()
    expect(within(fresh).getByText(/秒前|刚刚/)).toBeInTheDocument()
  })

  it('今日已签到的账号显示绿色徽标，未签到账号不显示', async () => {
    renderAccountsPage()

    const fresh = await screen.findByTestId('account-card-acc_mock_cn_01')
    expect(within(fresh).getByTestId('checked-in-acc_mock_cn_01')).toHaveTextContent('今日已签到')

    const relogin = screen.getByTestId('account-card-acc_mock_cn_02')
    expect(within(relogin).queryByText('今日已签到')).not.toBeInTheDocument()
    expect(within(relogin).getByText('未签到')).toBeInTheDocument()
  })

  it('表格视图同样把今日已签到标成绿色状态', async () => {
    renderAccountsPage()

    await screen.findByTestId('account-card-acc_mock_cn_01')
    fireEvent.click(screen.getByLabelText('表格视图'))

    const row = await screen.findByTestId('account-row-acc_mock_cn_01')
    const cell = within(row).getByText('今日已签到')
    expect(cell.closest('div')?.className).toContain('text-emerald-600')
  })

  it('stale 积分显示已过期，未查询积分的账号显示未签到', async () => {
    renderAccountsPage()

    const stale = await screen.findByTestId('account-card-acc_mock_ai_01')
    expect(within(stale).getAllByText(/已过期/).length).toBeGreaterThan(0)

    const relogin = screen.getByTestId('account-card-acc_mock_cn_02')
    expect(within(relogin).getByText('需重新登录')).toBeInTheDocument()
    expect(within(relogin).getByText('未签到')).toBeInTheDocument()
    expect(within(relogin).getByText('未查询')).toBeInTheDocument()
  })

  it('可以切换到表格视图', async () => {
    renderAccountsPage()

    await screen.findByTestId('account-card-acc_mock_cn_01')
    fireEvent.click(screen.getByLabelText('表格视图'))

    expect(await screen.findByRole('table', { name: '账号列表' })).toBeInTheDocument()
    expect(screen.getAllByTestId(/^account-row-/)).toHaveLength(3)
  })

  it('刷新全部积分立即显示任务进度', async () => {
    renderAccountsPage()

    await screen.findByTestId('account-card-acc_mock_cn_01')
    fireEvent.click(screen.getByTestId('refresh-all'))

    const progressbar = await screen.findByRole('progressbar', { name: '积分刷新进度' })
    expect(progressbar).toHaveAttribute('aria-valuemax', '3')
    expect(progressbar).toHaveAttribute('aria-valuemin', '0')
  })

  it('刷新任务完成后账号列表回源，数据时间回到刚刚', async () => {
    // 单账号让任务只要两轮轮询，测试更快
    const [onlyAccount] = mockAccounts()
    resetMock({ enabled: true, latencyMs: 0, accounts: [onlyAccount] })
    renderAccountsPage()

    const card = await screen.findByTestId(`account-card-${onlyAccount.id}`)
    expect(within(card).getByText(/秒前|刚刚/)).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('refresh-all'))

    await waitFor(
      () => {
        const refreshed = screen.getByTestId(`account-card-${onlyAccount.id}`)
        expect(within(refreshed).getByText('刚刚')).toBeInTheDocument()
      },
      { timeout: 6_000 },
    )
    expect(screen.getByText('1 / 1')).toBeInTheDocument()
  })
})

describe('账号页 · 大列表', () => {
  it('超过 100 行时启用虚拟滚动，不渲染全部行', async () => {
    // jsdom 里元素 clientHeight 恒为 0，虚拟化会算出 0 行；给滚动容器一个可见高度
    vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(600)
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(1000)

    const [template] = mockAccounts()
    const many = Array.from({ length: 120 }, (_, index) => ({
      ...template,
      id: `acc_bulk_${index}`,
      nickname: `Bulk ${index}`,
      uidMasked: `u***${1000 + index}`,
    }))
    resetMock({ enabled: true, latencyMs: 0, accounts: many })
    renderAccountsPage()

    await screen.findByTestId('account-card-acc_bulk_0')
    fireEvent.click(screen.getByLabelText('表格视图'))

    await screen.findByRole('table', { name: '账号列表' })
    await waitFor(
      () => expect(screen.queryAllByTestId(/^account-row-/).length).toBeGreaterThan(0),
      { timeout: 3_000 },
    )
    const rows = screen.getAllByTestId(/^account-row-/)
    expect(rows.length).toBeLessThan(120)
  })
})

describe('账号页 · 删除', () => {
  it('删除需要二次确认，确认后卡片消失', async () => {
    renderAccountsPage()

    await screen.findByTestId('account-card-acc_mock_cn_01')
    fireEvent.click(screen.getByLabelText('删除 Ablaze'))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/即将删除/)).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('delete-confirm'))

    await waitFor(() => {
      expect(screen.queryByTestId('account-card-acc_mock_cn_01')).not.toBeInTheDocument()
    })
    expect(screen.getByTestId('account-card-acc_mock_ai_01')).toBeInTheDocument()
  })

  it('取消删除时账号保留', async () => {
    renderAccountsPage()

    await screen.findByTestId('account-card-acc_mock_cn_01')
    fireEvent.click(screen.getByLabelText('删除 Ablaze'))
    await screen.findByRole('dialog')

    fireEvent.click(screen.getByTestId('delete-cancel'))

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
    expect(screen.getByTestId('account-card-acc_mock_cn_01')).toBeInTheDocument()
  })
})

describe('账号页 · 签到', () => {
  it('单账号签到走单账号接口并在卡片上显示进度', async () => {
    const account = { ...mockAccounts()[0], checkedInToday: false, lastCheckinAt: null }
    resetMock({ enabled: true, latencyMs: 0, accounts: [account] })
    renderAccountsPage()

    const card = await screen.findByTestId('account-card-acc_mock_cn_01')
    fireEvent.click(screen.getByTestId('checkin-acc_mock_cn_01'))

    await waitFor(() => {
      const posts = mockRequests().filter(
        (request) => request.method === 'POST' && request.path === '/api/accounts/acc_mock_cn_01/checkin',
      )
      expect(posts).toHaveLength(1)
    })

    await waitFor(
      () => expect(within(card).getByText('签到完成 1 / 1')).toBeInTheDocument(),
      { timeout: 8_000 },
    )
  })

  it('全部国内账号已签到后「全部签到」按钮变灰', async () => {
    const accounts = mockAccounts().map((account) =>
      account.variant === 'cn'
        ? { ...account, checkedInToday: true, lastCheckinAt: new Date().toISOString() }
        : account,
    )
    resetMock({ enabled: true, latencyMs: 0, accounts })
    renderAccountsPage()

    const button = await screen.findByTestId('checkin-all')
    await waitFor(() => expect(button).toBeDisabled())
    expect(button).toHaveAttribute('data-all-checked-in', 'true')
  })

  it('全部签到完成后账号回源，并写入任务日志', async () => {
    const target = mockAccounts().find((account) => account.id === 'acc_mock_cn_02')
    if (!target) throw new Error('缺少样例账号')
    resetMock({ enabled: true, latencyMs: 0, accounts: [target] })
    renderAccountsPage()

    const card = await screen.findByTestId('account-card-acc_mock_cn_02')
    expect(within(card).getByText('未签到')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('checkin-all'))

    await waitFor(
      () => {
        const refreshed = screen.getByTestId('account-card-acc_mock_cn_02')
        expect(within(refreshed).queryByText('未签到')).not.toBeInTheDocument()
      },
      { timeout: 8_000 },
    )

    const logs = mockCheckinLogs()
    const latest = logs.at(-1)
    expect(latest?.accountId).toBe('acc_mock_cn_02')
    expect(latest?.kind).toBe('checkin')
    expect(latest?.status).toBe('ok')

    expect(await screen.findByTestId('checkin-job-banner')).toHaveTextContent('签到完成')
  })
})

describe('账号页 · 切换入口', () => {
  it('页头“切换账号”打开全局弹窗，默认选中第一个账号与 workbuddy', async () => {
    renderAccountsPage()

    await screen.findByTestId('account-card-acc_mock_cn_01')
    expect(screen.queryByTestId('switch-acc_mock_cn_01')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('switch-global'))

    expect(await screen.findByTestId('switch-account')).toHaveValue('acc_mock_cn_01')
    expect(screen.getByTestId('switch-target')).toHaveValue('workbuddy')
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('账号页 · 新版布局', () => {
  it('标题带计数胶囊，卡片按 lg 双列网格', async () => {
    renderAccountsPage()

    await screen.findByTestId('account-card-acc_mock_cn_01')
    expect(screen.getByTestId('accounts-count')).toHaveTextContent('3')
    expect(screen.getByTestId('accounts-count')).toHaveAttribute('aria-label', '3 个账号')
    expect(screen.getByTestId('accounts-cards').className).toContain('lg:grid-cols-2')
  })

  it('卡片头展示五端图标与限额 chip', async () => {
    renderAccountsPage()

    const card = await screen.findByTestId('account-card-acc_mock_cn_01')
    expect(within(card).getAllByTestId(/^client-mark-/)).toHaveLength(5)
    // mock：Ablaze 有 2 个未恢复的受限模型
    expect(within(card).getByTestId('rate-limit-count')).toHaveTextContent('2')
  })

  it('省略号菜单保留 SwitchDialog 入口', async () => {
    renderAccountsPage()

    await screen.findByTestId('account-card-acc_mock_cn_01')
    fireEvent.click(screen.getByTestId('account-menu-acc_mock_cn_01'))
    fireEvent.click(screen.getByTestId('menu-switch-acc_mock_cn_01'))

    expect(await screen.findByTestId('switch-account')).toHaveValue('acc_mock_cn_01')
  })
})

describe('账号页 · 图标直连切号', () => {
  it('点击图标提交 target/accountId/restart，成功后回源当前端', async () => {
    renderAccountsPage()

    const card = await screen.findByTestId('account-card-acc_mock_cn_01')
    const workbuddy = within(card).getByTestId('client-mark-workbuddy')
    expect(workbuddy).not.toHaveAttribute('data-active')

    fireEvent.click(workbuddy)

    await waitFor(() => {
      const posts = mockRequests().filter(
        (request) => request.method === 'POST' && request.path === '/api/switch',
      )
      expect(posts).toHaveLength(1)
      expect(posts[0].body).toMatchObject({
        target: 'workbuddy',
        accountId: 'acc_mock_cn_01',
        options: { restart: true },
      })
    })

    // 进行中再点另一个端：全局禁用，不产生第二个请求
    fireEvent.click(within(card).getByTestId('client-mark-cli'))
    expect(
      mockRequests().filter(
        (request) => request.method === 'POST' && request.path === '/api/switch',
      ),
    ).toHaveLength(1)

    expect(await screen.findByText('切号完成', {}, { timeout: 6_000 })).toBeInTheDocument()
    await waitFor(
      () =>
        expect(within(card).getByTestId('client-mark-workbuddy')).toHaveAttribute(
          'data-active',
          'true',
        ),
      { timeout: 6_000 },
    )
  })

  it('sidecar 不可用时给出 503 文案的 toast', async () => {
    renderAccountsPage()
    const card = await screen.findByTestId('account-card-acc_mock_cn_01')

    vi.spyOn(api, 'switchAccount').mockRejectedValueOnce(
      new ApiError(503, 'sidecar_unavailable', 'sidecar 未运行'),
    )

    fireEvent.click(within(card).getByTestId('client-mark-cli'))

    expect(
      await screen.findByText(/sidecar 未运行/, {}, { timeout: 3_000 }),
    ).toBeInTheDocument()
  })

  it('CLI 返回 restartRequired 时提示重启会话', async () => {
    resetMock({ enabled: true, latencyMs: 0, pollIntervalMs: 20, switchRestartRequired: true })
    renderAccountsPage()

    const card = await screen.findByTestId('account-card-acc_mock_cn_01')
    fireEvent.click(within(card).getByTestId('client-mark-cli'))

    expect(
      await screen.findByText(/请重启 CLI 会话/, {}, { timeout: 6_000 }),
    ).toBeInTheDocument()
  })
})

describe('账号页 · 退出客户端登录', () => {
  it('确认退出后 clients 回源，当前端勾消失', async () => {
    renderAccountsPage()

    const card = await screen.findByTestId('account-card-acc_mock_cn_01')
    const ide = within(card).getByTestId('client-mark-ide')
    expect(ide).toHaveAttribute('data-active', 'true')

    fireEvent.click(ide)
    expect(await screen.findByRole('dialog')).toHaveTextContent('退出 CodeBuddy IDE 登录？')
    expect(within(screen.getByRole('dialog')).getByText('Ablaze')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('logout-confirm'))

    await waitFor(() => {
      expect(
        mockRequests().some(
          (request) => request.method === 'POST' && request.path === '/api/clients/logout',
        ),
      ).toBe(true)
    })
    expect(await screen.findByText('已退出 CodeBuddy IDE 登录')).toBeInTheDocument()
    await waitFor(() =>
      expect(within(card).getByTestId('client-mark-ide')).not.toHaveAttribute('data-active'),
    )
  })
})

describe('账号页 · 切号乐观 UI', () => {
  it('点击图标立即乐观高亮，job 成功后回源真实探测', async () => {
    resetMock({ enabled: true, latencyMs: 0, pollIntervalMs: 300 })
    renderAccountsPage()

    const card = await screen.findByTestId('account-card-acc_mock_cn_01')
    const workbuddy = within(card).getByTestId('client-mark-workbuddy')
    expect(workbuddy).not.toHaveAttribute('data-active')
    const before = mockRequests().filter(
      (request) => request.method === 'GET' && request.path === '/api/clients/workbuddy',
    ).length

    fireEvent.click(workbuddy)

    // job 还在轮询时就已经变绿（乐观缓存），不等待任务完成
    await waitFor(
      () =>
        expect(within(card).getByTestId('client-mark-workbuddy')).toHaveAttribute(
          'data-active',
          'true',
        ),
      { timeout: 800 },
    )

    expect(await screen.findByText('切号完成', {}, { timeout: 6_000 })).toBeInTheDocument()
    await waitFor(() => {
      const after = mockRequests().filter(
        (request) => request.method === 'GET' && request.path === '/api/clients/workbuddy',
      ).length
      expect(after).toBeGreaterThan(before)
    })
    expect(within(card).getByTestId('client-mark-workbuddy')).toHaveAttribute(
      'data-active',
      'true',
    )
  })

  it('切号请求失败时回滚乐观高亮', async () => {
    renderAccountsPage()

    const card = await screen.findByTestId('account-card-acc_mock_cn_01')
    const workbuddy = within(card).getByTestId('client-mark-workbuddy')
    const deferred: { reject?: (error: unknown) => void } = {}
    vi.spyOn(api, 'switchAccount').mockImplementation(
      () =>
        new Promise((_resolve, reject) => {
          deferred.reject = reject
        }),
    )

    fireEvent.click(workbuddy)
    await waitFor(
      () =>
        expect(within(card).getByTestId('client-mark-workbuddy')).toHaveAttribute(
          'data-active',
          'true',
        ),
      { timeout: 800 },
    )

    deferred.reject?.(new ApiError(503, 'sidecar_unavailable', 'sidecar 未运行'))

    await waitFor(() =>
      expect(within(card).getByTestId('client-mark-workbuddy')).not.toHaveAttribute(
        'data-active',
      ),
    )
  })
})
