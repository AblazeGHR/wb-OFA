import { useState } from 'react'
import { describeError, isUnauthorized } from '../../lib/api'
import { useNow } from '../../lib/clock'
import { cn } from '../../lib/cn'
import { formatRelative } from '../../lib/format'
import type { Account } from '../../lib/types'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { AccountsSkeleton } from '../ui/Skeleton'
import { IconAlert, IconCheck, IconGrid, IconPlus, IconQrCode, IconRefresh, IconTable } from '../ui/icons'
import { AccountCard } from '../../features/accounts/AccountCard'
import { AccountTable } from '../../features/accounts/AccountTable'
import { DeleteAccountDialog } from '../../features/accounts/DeleteAccountDialog'
import { useAccounts } from '../../features/accounts/queries'
import { LoginDialog } from '../../features/auth/LoginDialog'
import { AdminTokenPrompt } from '../../features/system/AdminTokenPrompt'
import { SwitchDialog } from '../../features/switch/SwitchDialog'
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
export default function AccountsPage() {
  const { data, isPending, isError, error, refetch, isFetching } = useAccounts()
  const [view, setView] = useState<ViewMode>(readViewMode)
  const [loginOpen, setLoginOpen] = useState(false)
  const [accountToDelete, setAccountToDelete] = useState<Account | null>(null)
  const [accountToSwitch, setAccountToSwitch] = useState<Account | null>(null)
  const refreshAll = useAccountJob('credits')
  const checkinAll = useAccountJob('checkin')
  const now = useNow()

  const accounts = data?.accounts ?? []

  useJobToast(refreshAll.job, '积分刷新完成')
  useJobToast(checkinAll.job, '签到完成')
  useStartErrorToast(refreshAll.startError ?? checkinAll.startError)

  const changeView = (mode: ViewMode) => {
    setView(mode)
    persistViewMode(mode)
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">账号</h1>
            {accounts.length > 0 ? <Badge tone="neutral">{accounts.length}</Badge> : null}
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

        <div className="flex flex-wrap items-center gap-2">
          <div
            className="flex items-center rounded-lg border border-slate-200 bg-white p-0.5 dark:border-slate-800 dark:bg-slate-900"
            role="group"
            aria-label="切换视图"
          >
            <button
              type="button"
              aria-pressed={view === 'cards'}
              aria-label="卡片视图"
              title="卡片视图"
              onClick={() => changeView('cards')}
              className={cn(
                'grid h-7 w-8 place-items-center rounded-md transition-colors',
                view === 'cards'
                  ? 'bg-slate-100 text-slate-900 dark:bg-slate-800 dark:text-slate-100'
                  : 'text-slate-400 hover:text-slate-600 dark:hover:text-slate-200',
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
                'grid h-7 w-8 place-items-center rounded-md transition-colors',
                view === 'table'
                  ? 'bg-slate-100 text-slate-900 dark:bg-slate-800 dark:text-slate-100'
                  : 'text-slate-400 hover:text-slate-600 dark:hover:text-slate-200',
              )}
            >
              <IconTable />
            </button>
          </div>

          <Button
            variant="secondary"
            loading={refreshAll.isRunning}
            disabled={accounts.length === 0}
            onClick={() => refreshAll.start()}
            data-testid="refresh-all"
          >
            <IconRefresh />
            刷新全部积分
          </Button>

          <Button
            variant="secondary"
            loading={checkinAll.isRunning}
            disabled={accounts.length === 0}
            onClick={() => checkinAll.start()}
            data-testid="checkin-all"
          >
            <IconCheck />
            全部签到
          </Button>

          <Button variant="primary" onClick={() => setLoginOpen(true)} data-testid="add-account">
            <IconPlus />
            添加账号
          </Button>
        </div>
      </div>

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
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3" data-testid="accounts-cards">
            {accounts.map((account) => (
              <AccountCard
                key={account.id}
                account={account}
                onDelete={setAccountToDelete}
                onSwitch={setAccountToSwitch}
              />
            ))}
          </div>
        ) : (
          <AccountTable accounts={accounts} onDelete={setAccountToDelete} />
        )
      ) : null}

      <p className="text-[11px] text-slate-400 dark:text-slate-500">
        界面不展示 token；账号凭据以 DPAPI 加密存放在本机。积分超过设置里的缓存有效期（默认 5 分钟）未刷新会标记为已过期，签到结果见任务记录。
      </p>

      <LoginDialog open={loginOpen} onClose={() => setLoginOpen(false)} />
      <DeleteAccountDialog account={accountToDelete} onClose={() => setAccountToDelete(null)} />
      <SwitchDialog
        open={accountToSwitch !== null}
        accountId={accountToSwitch?.id}
        onClose={() => setAccountToSwitch(null)}
      />
    </div>
  )
}
