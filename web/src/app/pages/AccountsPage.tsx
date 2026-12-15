import { useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { describeError, isUnauthorized } from '../../lib/api'
import { useNow } from '../../lib/clock'
import { cn } from '../../lib/cn'
import { formatRelative } from '../../lib/format'
import type { Account, ClientTarget } from '../../lib/types'
import { Button } from '../ui/Button'
import { AccountsSkeleton } from '../ui/Skeleton'
import { IconAlert, IconCheck, IconGrid, IconMonitor, IconPlus, IconQrCode, IconRefresh, IconTable } from '../ui/icons'
import { AccountCard } from '../../features/accounts/AccountCard'
import { ExportAccountsDialog, ImportAccountsDialog } from '../../features/accounts/AccountTransferDialogs'
import { AccountTable } from '../../features/accounts/AccountTable'
import { DeleteAccountDialog } from '../../features/accounts/DeleteAccountDialog'
import { accountsQueryKey, useAccounts, useCheckinStatus } from '../../features/accounts/queries'
import { LoginDialog } from '../../features/auth/LoginDialog'
import { AdminTokenPrompt } from '../../features/system/AdminTokenPrompt'
import { SwitchDialog } from '../../features/switch/SwitchDialog'
import { useDirectSwitch } from '../../features/switch/useDirectSwitch'
import { useClientProbes } from '../../features/clients/queries'
import { rateLimitsByAccount, useRateLimits } from '../../features/accounts/rate-limits'
import { JobProgressBanner } from '../../features/jobs/JobProgressBanner'
import { useAccountJob } from '../../features/jobs/useAccountJob'
import { useJobToast, useStartErrorToast } from '../../features/jobs/useJobToast'

type ViewMode = 'cards' | 'table'

const VIEW_STORAGE_KEY = 'ofa.accounts.view'

function readViewMode(): ViewMode {
  try {
    return localStorage.getItem(VIEW_STORAGE_KEY) === 'table' ? 'table' : 'cards'
  } catch {
    return 'cards'
  }
}

function persistViewMode(mode: ViewMode): void {
  try {
    localStorage.setItem(VIEW_STORAGE_KEY, mode)
  } catch {
    /* 忽略隐私模式下的写入失败 */
  }
}

/** 账号页（M1+）：卡片/表格切换、扫码登录、积分刷新与签到、删除。 */
const FIRST_OPEN_REFRESH_KEY = 'ofa.accounts.autoRefreshOnOpen'

export default function AccountsPage() {
  const { data, isPending, isError, error, refetch, isFetching } = useAccounts()
  const queryClient = useQueryClient()
  const [view, setView] = useState<ViewMode>(readViewMode)
  const [loginOpen, setLoginOpen] = useState(false)
  const [accountToDelete, setAccountToDelete] = useState<Account | null>(null)
  const [accountToSwitch, setAccountToSwitch] = useState<Account | null>(null)
  const [switchOpen, setSwitchOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [exportAllOpen, setExportAllOpen] = useState(false)
  const [exportAccount, setExportAccount] = useState<Account | null>(null)
  const refreshAll = useAccountJob('credits')
  const checkinAll = useAccountJob('checkin')
  const firstOpenRef = useRef(false)
  const now = useNow()
  const clientProbes = useClientProbes()
  const rateLimitsQuery = useRateLimits()
  const directSwitch = useDirectSwitch()

  const accounts = data?.accounts ?? []
  const checkinStatusQuery = useCheckinStatus(accounts.length > 0)

  // 首次打开账号页自动刷新一次积分（每个标签页会话只触发一次，避免来回切页反复打上游）
  useEffect(() => {
    if (firstOpenRef.current || accounts.length === 0 || refreshAll.isRunning) return
    firstOpenRef.current = true
    try {
      if (sessionStorage.getItem(FIRST_OPEN_REFRESH_KEY) === '1') return
      sessionStorage.setItem(FIRST_OPEN_REFRESH_KEY, '1')
    } catch {
      return
    }
    refreshAll.start()
  }, [accounts.length, refreshAll.isRunning, refreshAll.start])

  // 上游探测优先于本地 lastCheckinAt：在 wb-switch/客户端签过、OFA 没记录时也能显示已签到。
  const checkinByAccount = useMemo(
    () => new Map((checkinStatusQuery.data?.accounts ?? []).map((entry) => [entry.accountId, entry])),
    [checkinStatusQuery.data],
  )
  const viewAccounts = useMemo(
    () =>
      accounts.map((account) => {
        const entry = checkinByAccount.get(account.id)
        return entry?.supported ? { ...account, checkedInToday: entry.checkedInToday } : account
      }),
    [accounts, checkinByAccount],
  )

  // 探测确认「今日已签到」但本地还没记录时，回源一次列表，让徽标/最后签到同步。
  useEffect(() => {
    const entries = checkinStatusQuery.data?.accounts
    if (!entries?.length) return
    const changed = entries.some(
      (entry) => entry.checkedInToday && !accounts.find((account) => account.id === entry.accountId)?.checkedInToday,
    )
    if (changed) void queryClient.invalidateQueries({ queryKey: accountsQueryKey })
  }, [checkinStatusQuery.data, accounts, queryClient])

  const checkinEligible = viewAccounts.filter((account) => account.variant === 'cn')
  const noCheckinTargets = checkinEligible.length === 0
  const allCheckedIn =
    !noCheckinTargets && checkinEligible.every((account) => account.checkedInToday)

  const probes = clientProbes.probes
  const rateLimits = useMemo(
    () => rateLimitsByAccount(rateLimitsQuery.data),
    [rateLimitsQuery.data],
  )

  const handleDirectSwitch = (account: Account, target: ClientTarget) => {
    directSwitch.start(account.id, target)
  }

  useJobToast(refreshAll.job, '积分刷新完成')
  useJobToast(checkinAll.job, '签到完成')
  useStartErrorToast(refreshAll.startError ?? checkinAll.startError)

  const changeView = (mode: ViewMode) => {
    setView(mode)
    persistViewMode(mode)
  }

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">账号</h1>
            <span
              data-testid="accounts-count"
              aria-label={`${accounts.length} 个账号`}
              className="inline-flex h-6 min-w-6 items-center justify-center rounded-full bg-slate-100 px-1.5 text-[11px] font-medium tabular-nums text-slate-600 dark:bg-slate-800 dark:text-slate-300"
            >
              {accounts.length}
            </span>
            {isFetching && !isPending ? (
              <span className="text-[11px] text-slate-400 dark:text-slate-500">同步中…</span>
            ) : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            {data
              ? `账号快照 ${formatRelative(data.snapshotAt, now)} · 只读本地缓存，刷新才访问上游`
              : '账号库与扫码登录'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <div className="flex items-center gap-1" role="group" aria-label="切换视图">
            <button
              type="button"
              aria-pressed={view === 'cards'}
              aria-label="卡片视图"
              title="卡片视图"
              onClick={() => changeView('cards')}
              className={cn(
                'grid size-9 place-items-center rounded-lg border transition-colors',
                view === 'cards'
                  ? 'border-indigo-200 bg-indigo-50 text-indigo-600 dark:border-indigo-400/30 dark:bg-indigo-500/10 dark:text-indigo-300'
                  : 'border-slate-200 bg-white text-slate-400 hover:text-slate-700 dark:border-slate-800 dark:bg-slate-900 dark:hover:text-slate-200',
              )}
            >
              <IconGrid />
            </button>
            <button
              type="button"
              aria-pressed={view === 'table'}
              aria-label="表格视图"
              title="表格视图"
              onClick={() => changeView('table')}
              className={cn(
                'grid size-9 place-items-center rounded-lg border transition-colors',
                view === 'table'
                  ? 'border-indigo-200 bg-indigo-50 text-indigo-600 dark:border-indigo-400/30 dark:bg-indigo-500/10 dark:text-indigo-300'
                  : 'border-slate-200 bg-white text-slate-400 hover:text-slate-700 dark:border-slate-800 dark:bg-slate-900 dark:hover:text-slate-200',
              )}
            >
              <IconTable />
            </button>
          </div>

          <button
            type="button"
            aria-label="刷新全部积分"
            title="刷新全部积分"
            disabled={accounts.length === 0 || refreshAll.isRunning}
            onClick={() => refreshAll.start()}
            data-testid="refresh-all"
            className="grid size-9 place-items-center rounded-lg border border-slate-200 bg-white text-slate-500 transition-colors hover:text-slate-900 disabled:cursor-not-allowed disabled:opacity-50 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
          >
            <IconRefresh className={refreshAll.isRunning ? 'animate-spin' : undefined} />
          </button>

          <Button
            variant="secondary"
            onClick={() => setSwitchOpen(true)}
            data-testid="switch-global"
            title="选择账号与目标客户端进行切号"
          >
            <IconMonitor />
            切换账号
          </Button>

          <Button
            variant="secondary"
            loading={checkinAll.isRunning}
            disabled={accounts.length === 0 || noCheckinTargets || allCheckedIn}
            onClick={() => checkinAll.start()}
            title={
              allCheckedIn
                ? '今日全部账号已签到'
                : noCheckinTargets
                  ? '没有需要签到的国内版账号'
                  : '签到全部国内版账号'
            }
            data-testid="checkin-all"
            data-all-checked-in={allCheckedIn ? 'true' : 'false'}
          >
            <IconCheck />
            全部签到
          </Button>

          <Button
            variant="secondary"
            onClick={() => setImportOpen(true)}
            data-testid="import-accounts"
            title="从导出文件导入，或粘贴官方 CODEBUDDY_AUTH_TOKEN"
          >
            导入
          </Button>

          <Button
            variant="secondary"
            onClick={() => setExportAllOpen(true)}
            disabled={accounts.length === 0}
            data-testid="export-all-accounts"
            title="导出全部账号（含明文凭据）"
          >
            导出全部
          </Button>

          <Button variant="primary" onClick={() => setLoginOpen(true)} data-testid="add-account">
            <IconPlus />
            添加账号
          </Button>
        </div>
      </header>

      {refreshAll.job ? (
        <JobProgressBanner
          job={refreshAll.job}
          ariaLabel="积分刷新进度"
          runningLabel="正在刷新积分"
          doneLabel="积分刷新完成"
          testId="credits-job-banner"
        />
      ) : null}

      {checkinAll.job ? (
        <JobProgressBanner
          job={checkinAll.job}
          ariaLabel="签到进度"
          runningLabel="正在签到"
          doneLabel="签到完成"
          testId="checkin-job-banner"
        />
      ) : null}

      {isError ? (
        <div
          role="alert"
          className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2">
              <IconAlert className="h-4 w-4 shrink-0" />
              无法加载账号：{describeError(error)}
            </span>
            <Button size="sm" variant="secondary" onClick={() => void refetch()}>
              重试
            </Button>
          </div>
          {isUnauthorized(error) ? <AdminTokenPrompt onRetried={() => void refetch()} /> : null}
        </div>
      ) : null}

      {isPending ? <AccountsSkeleton /> : null}

      {!isPending && !isError && accounts.length === 0 ? (
        <div
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-16 text-center dark:border-slate-700 dark:bg-slate-900/40"
          data-testid="accounts-empty"
        >
          <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500">
            <IconQrCode className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-sm font-semibold text-slate-900 dark:text-slate-100">
            还没有账号
          </h2>
          <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            扫码登录一个国内版或国际版账号，之后就能在这里查看积分、数据新鲜度与签到状态。
          </p>
          <Button variant="primary" className="mt-4" onClick={() => setLoginOpen(true)}>
            <IconPlus />
            添加账号
          </Button>
        </div>
      ) : null}

      {!isPending && accounts.length > 0 ? (
        view === 'cards' ? (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2" data-testid="accounts-cards">
            {viewAccounts.map((account) => (
              <AccountCard
                key={account.id}
                account={account}
                probes={probes}
                rateLimits={rateLimits.get(account.id)}
                switchBusy={directSwitch.busy}
                switchingTarget={
                  directSwitch.pending?.accountId === account.id
                    ? directSwitch.pending.target
                    : null
                }
                onDirectSwitch={handleDirectSwitch}
                onDelete={setAccountToDelete}
                onSwitch={setAccountToSwitch}
                onExport={setExportAccount}
              />
            ))}
          </div>
        ) : (
          <AccountTable
            accounts={viewAccounts}
            onDelete={setAccountToDelete}
            onExport={setExportAccount}
          />
        )
      ) : null}

      <p className="text-[11px] text-slate-400 dark:text-slate-500">
        界面不展示 token；账号凭据以 DPAPI 加密存放在本机。积分超过设置里的缓存有效期（默认 5 分钟）未刷新会标记为已过期，签到结果见任务记录。
      </p>

      <LoginDialog open={loginOpen} onClose={() => setLoginOpen(false)} />
      <ImportAccountsDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={() => void queryClient.invalidateQueries({ queryKey: accountsQueryKey })}
      />
      <ExportAccountsDialog
        open={exportAllOpen}
        onClose={() => setExportAllOpen(false)}
      />
      <ExportAccountsDialog
        open={exportAccount !== null}
        account={exportAccount}
        onClose={() => setExportAccount(null)}
      />
      <DeleteAccountDialog account={accountToDelete} onClose={() => setAccountToDelete(null)} />
      <SwitchDialog
        open={accountToSwitch !== null}
        accountId={accountToSwitch?.id}
        onClose={() => setAccountToSwitch(null)}
      />
      <SwitchDialog open={switchOpen} onClose={() => setSwitchOpen(false)} />
    </div>
  )
}
