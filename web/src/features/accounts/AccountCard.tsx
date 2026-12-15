import { useRef, useState, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { cn } from '../../lib/cn'
import {
  formatClock,
  formatCreditAmount,
  formatCreditsAge,
  formatDateTime,
  formatJobProgress,
  isTerminalJobStatus,
  jobErrorMessage,
  statusLabel,
  variantLabel,
} from '../../lib/format'
import { useNow } from '../../lib/clock'
import { ApiError, api, describeError } from '../../lib/api'
import type { Account, ClientProbe, ClientTarget, Job, RateLimitEntry } from '../../lib/types'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { Dialog } from '../../app/ui/Dialog'
import { useToast } from '../../app/ui/toast'
import {
  IconArrowRight,
  IconDownload,
  IconCheck,
  IconClock,
  IconMore,
  IconRefresh,
  IconSpinner,
  IconSparkle,
  IconTrash,
} from '../../app/ui/icons'
import { ClientIconGroup, probeHasAccount } from './ClientMarks'
import { CLIENT_LABEL } from '../clients/presentation'
import { clientsQueryKey } from '../clients/queries'
import { accountsQueryKey } from './queries'
import { CreditPackageRow, CreditPackagesDialog } from './CreditPackages'
import { RateLimitChip } from './RateLimitChip'
import { sortedCreditPackages, statusTone } from './presentation'
import { useAccountJob } from '../jobs/useAccountJob'

export interface AccountCardProps {
  account: Account
  /** `GET /api/clients` 的探测结果；sidecar 不可用时为空数组。 */
  probes: ClientProbe[]
  rateLimits?: RateLimitEntry[]
  /** 任一端直连切号进行中：禁止再点。 */
  switchBusy: boolean
  /** 正在切换的目标端（只有它显示 spinner）。 */
  switchingTarget: ClientTarget | null
  onDirectSwitch: (account: Account, target: ClientTarget) => void
  onDelete: (account: Account) => void
  /** 打开 SwitchDialog（可选复制会话/重启）。 */
  onSwitch: (account: Account) => void
  /** 导出该账号完整凭据（含 token）。 */
  onExport?: (account: Account) => void
}

function jobLine(job: Job | null, doneLabel: string, runningLabel: string): string | null {
  if (!job) return null
  if (!isTerminalJobStatus(job.status)) {
    return `${job.message || runningLabel} ${formatJobProgress(job)}`
  }
  if (job.status === 'done') return `${doneLabel} ${formatJobProgress(job)}`
  return jobErrorMessage(job)
}

function MenuItem({
  children,
  onClick,
  tone = 'default',
  testId,
  disabled = false,
}: {
  children: ReactNode
  onClick: () => void
  tone?: 'default' | 'danger'
  testId?: string
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      data-testid={testId}
      disabled={disabled}
      onClick={onClick}
      className={cn(
        'flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors',
        'disabled:cursor-not-allowed disabled:opacity-45',
        tone === 'danger'
          ? 'text-rose-600 hover:bg-rose-50 dark:text-rose-400 dark:hover:bg-rose-500/10'
          : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100',
      )}
    >
      {children}
    </button>
  )
}

/**
 * 账号卡片：wb-switch 的布局结构 + OFA 现有配色。
 *
 * - 头部：昵称/状态 + 五端图标（点击直连切号）+ 更多菜单；
 * - 身体：大号积分、数据时间、最近到期的 2 个积分包、全部积分包弹窗；
 * - 底部：切换账号（SwitchDialog）、刷新、签到、删除。
 */
export function AccountCard({
  account,
  probes,
  rateLimits,
  switchBusy,
  switchingTarget,
  onDirectSwitch,
  onDelete,
  onSwitch,
  onExport,
}: AccountCardProps) {
  const refresh = useAccountJob('credits')
  const checkin = useAccountJob('checkin')
  const now = useNow()
  const queryClient = useQueryClient()
  const toast = useToast()
  const [packagesOpen, setPackagesOpen] = useState(false)
  const [logoutTarget, setLogoutTarget] = useState<ClientTarget | null>(null)
  const [logoutError, setLogoutError] = useState<string | null>(null)
  const menuRef = useRef<HTMLDetailsElement>(null)

  const logout = useMutation({
    mutationFn: (target: ClientTarget) =>
      api.logoutClient({ target, variant: account.variant }),
    onSuccess: (_response, target) => {
      toast.push(`已退出 ${CLIENT_LABEL[target]} 登录`, 'success')
      void queryClient.invalidateQueries({ queryKey: clientsQueryKey, refetchType: 'all' })
      void queryClient.invalidateQueries({ queryKey: accountsQueryKey, refetchType: 'all' })
      setLogoutTarget(null)
      setLogoutError(null)
    },
    onError: (error, target) => {
      setLogoutError(
        error instanceof ApiError && error.code === 'client_running'
          ? `请先退出 ${CLIENT_LABEL[target]} 再试`
          : describeError(error),
      )
    },
  })

  const displayName = account.nickname || account.id
  const credits = account.credits
  const packages = sortedCreditPackages(credits)
  const visiblePackages = packages.filter((pkg) => pkg.remaining > 0).slice(0, 2)
  const activeProbe = probes.find((probe) => probeHasAccount(probe, account.id))
  const attention = !credits || credits.stale || Boolean(credits.error)

  const total = formatCreditAmount(credits?.remaining)
  const clock = !credits
    ? '未查询'
    : credits.error
      ? '更新失败'
      : credits.stale
        ? '已过期'
        : credits.updatedAt
          ? `${formatClock(credits.updatedAt)} 更新`
          : '未查询'
  const age = formatCreditsAge(credits, now)

  const creditsLine = jobLine(refresh.job, '积分已更新', '刷新中')
  const checkinLine = jobLine(checkin.job, '签到完成', '签到中')

  const closeMenu = () => menuRef.current?.removeAttribute('open')

  const openLogout = (target: ClientTarget) => {
    logout.reset()
    setLogoutError(null)
    setLogoutTarget(target)
  }

  const closeLogout = () => {
    if (logout.isPending) return
    setLogoutTarget(null)
    setLogoutError(null)
    logout.reset()
  }

  return (
    <>
      <article
        data-testid={`account-card-${account.id}`}
        aria-busy={refresh.isRunning || checkin.isRunning || switchBusy}
        className={cn(
          'relative flex flex-col rounded-2xl border border-slate-200 bg-white shadow-[0_1px_2px_rgba(15,23,42,.025),0_10px_28px_rgba(15,23,42,.035)]',
          'transition-shadow hover:shadow-[0_2px_4px_rgba(15,23,42,.04),0_14px_34px_rgba(15,23,42,.055)]',
          'hover:z-10 focus-within:z-20 dark:border-slate-800 dark:bg-slate-900',
        )}
      >
        <header
          className={cn(
            'relative flex items-start gap-3 rounded-t-2xl border-b border-slate-100 px-5 py-3.5 dark:border-slate-800',
            activeProbe
              ? 'bg-emerald-50/50 dark:bg-emerald-500/[0.06]'
              : 'bg-slate-50/60 dark:bg-white/[0.02]',
          )}
        >
          <div className="pointer-events-none absolute inset-0 overflow-hidden rounded-t-2xl">
            <div
              className={cn(
                'absolute -right-10 -top-16 size-24 rounded-full blur-2xl',
                activeProbe ? 'bg-emerald-500/15' : 'bg-slate-400/10',
              )}
            />
          </div>

          <div className="relative z-10 min-w-0 flex-1">
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              <h3
                className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100"
                title={displayName}
              >
                {account.nickname || '未命名账号'}
              </h3>
              <Badge tone={account.variant === 'cn' ? 'info' : 'neutral'}>
                {variantLabel(account.variant)}
              </Badge>
              <Badge tone={statusTone(account.status)}>{statusLabel(account.status)}</Badge>
              {account.checkedInToday ? (
                <span data-testid={`checked-in-${account.id}`}>
                  <Badge tone="success">今日已签到</Badge>
                </span>
              ) : null}
              <RateLimitChip entries={rateLimits} />
            </div>
            <p className="mt-0.5 truncate font-mono text-[11px] text-slate-400 dark:text-slate-500">
              {account.uidMasked || account.id}
            </p>
          </div>

          <div className="relative z-10 flex shrink-0 items-center gap-1.5">
            <ClientIconGroup
              accountId={account.id}
              variant={account.variant}
              probes={probes}
              busy={switchBusy}
              switchingTarget={switchingTarget}
              onSwitch={(target) => onDirectSwitch(account, target)}
              onLogout={openLogout}
            />
            <details ref={menuRef} className="relative">
              <summary
                aria-label={`更多账号操作 ${displayName}`}
                title="更多账号操作"
                data-testid={`account-menu-${account.id}`}
                className="grid size-7 cursor-pointer list-none place-items-center rounded-lg text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200 [&::-webkit-details-marker]:hidden"
              >
                <IconMore />
              </summary>
              <div className="absolute right-0 top-full z-30 mt-1 w-44 rounded-xl border border-slate-200 bg-white p-1 shadow-xl dark:border-slate-700 dark:bg-slate-900">
                <MenuItem
                  testId={`menu-switch-${account.id}`}
                  onClick={() => {
                    closeMenu()
                    onSwitch(account)
                  }}
                >
                  切换账号…
                </MenuItem>
                <MenuItem
                  onClick={() => {
                    closeMenu()
                    refresh.start(account.id)
                  }}
                >
                  刷新积分
                </MenuItem>
                <MenuItem
                  disabled={account.checkedInToday}
                  onClick={() => {
                    closeMenu()
                    if (!account.checkedInToday) checkin.start(account.id)
                  }}
                >
                  {account.checkedInToday ? '今日已签到' : '立即签到'}
                </MenuItem>
                {onExport ? (
                  <MenuItem
                    testId={`menu-export-${account.id}`}
                    onClick={() => {
                      closeMenu()
                      onExport(account)
                    }}
                  >
                    <IconDownload className="h-3.5 w-3.5" />
                    导出此账号
                  </MenuItem>
                ) : null}
                <div className="my-1 border-t border-slate-100 dark:border-slate-800" />
                <MenuItem
                  tone="danger"
                  onClick={() => {
                    closeMenu()
                    onDelete(account)
                  }}
                >
                  <IconTrash className="h-3.5 w-3.5" />
                  删除账号
                </MenuItem>
              </div>
            </details>
          </div>
        </header>

        <section className="flex min-w-0 flex-1 flex-col px-5 pb-4 pt-4">
          <div className="flex items-start justify-between gap-3">
            <div className="flex min-w-0 items-baseline gap-2">
              <IconSparkle
                className="h-4 w-4 shrink-0 self-center text-slate-400 dark:text-slate-500"
                aria-hidden="true"
              />
              <strong
                data-testid="credits-total"
                className="text-[22px] font-semibold leading-none tracking-[-0.025em] tabular-nums text-slate-900 dark:text-slate-100"
              >
                {total}
              </strong>
              <span className="whitespace-nowrap text-xs text-slate-500 dark:text-slate-400">
                {credits ? `${packages.length} 个积分包` : ''}
              </span>
            </div>
            <div className="shrink-0 text-right">
              <span
                className={cn(
                  'inline-flex items-center gap-1 text-[11px] tabular-nums',
                  attention
                    ? 'text-amber-600 dark:text-amber-400'
                    : 'text-slate-400 dark:text-slate-500',
                )}
                title={credits?.error ?? undefined}
              >
                <IconClock className="h-3.5 w-3.5" />
                {clock}
              </span>
              {credits?.updatedAt ? (
                <div className="mt-0.5 text-[10px] tabular-nums text-slate-400 dark:text-slate-500">
                  {age}
                </div>
              ) : null}
            </div>
          </div>

          <div className="mt-4 flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium text-slate-500 dark:text-slate-400">
              近期到期
            </span>
            {packages.length > 0 ? (
              <button
                type="button"
                onClick={() => setPackagesOpen(true)}
                data-testid="open-packages"
                className="inline-flex shrink-0 items-center gap-1 text-[11px] font-medium text-indigo-600 transition-colors hover:text-indigo-500 dark:text-indigo-300 dark:hover:text-indigo-200"
              >
                查看全部积分包
                <IconArrowRight className="h-3.5 w-3.5" />
              </button>
            ) : null}
          </div>

          <div className="mt-2 space-y-2.5">
            {!credits ? (
              <div className="flex items-center justify-between gap-2 rounded-xl border border-dashed border-slate-200 px-3 py-2.5 text-[11px] text-slate-500 dark:border-slate-700 dark:text-slate-400">
                <span>积分尚未查询</span>
                <button
                  type="button"
                  onClick={() => refresh.start(account.id)}
                  data-testid={`credits-empty-refresh-${account.id}`}
                  className="font-medium text-indigo-600 hover:text-indigo-500 dark:text-indigo-300 dark:hover:text-indigo-200"
                >
                  {refresh.isRunning ? '刷新中…' : '刷新'}
                </button>
              </div>
            ) : visiblePackages.length === 0 ? (
              <div className="flex items-center justify-between gap-2 rounded-xl border border-dashed border-slate-200 px-3 py-2.5 text-[11px] text-slate-500 dark:border-slate-700 dark:text-slate-400">
                <span>暂无可用积分包</span>
                <button
                  type="button"
                  onClick={() => refresh.start(account.id)}
                  className="font-medium text-indigo-600 hover:text-indigo-500 dark:text-indigo-300 dark:hover:text-indigo-200"
                >
                  {refresh.isRunning ? '刷新中…' : '刷新'}
                </button>
              </div>
            ) : (
              visiblePackages.map((pkg, index) => (
                <CreditPackageRow
                  key={`${pkg.label}-${pkg.expireAt ?? 'none'}-${index}`}
                  pkg={pkg}
                  nowMs={now}
                  index={index}
                />
              ))
            )}
          </div>

          <dl className="mt-3 grid grid-cols-2 gap-2 border-t border-slate-100 pt-2.5 text-[11px] dark:border-slate-800">
            <div>
              <dt className="text-slate-400 dark:text-slate-500">最后签到</dt>
              <dd className="mt-0.5 tabular-nums text-slate-600 dark:text-slate-300">
                {account.lastCheckinAt ? formatDateTime(account.lastCheckinAt) : '未签到'}
              </dd>
            </div>
            <div>
              <dt className="text-slate-400 dark:text-slate-500">凭据到期</dt>
              <dd className="mt-0.5 tabular-nums text-slate-600 dark:text-slate-300">
                {account.tokenExpiresAt ? formatDateTime(account.tokenExpiresAt) : '未知'}
              </dd>
            </div>
          </dl>

          {creditsLine ? (
            <p role="status" className="mt-2 text-[11px] tabular-nums text-slate-500 dark:text-slate-400">
              {creditsLine}
            </p>
          ) : null}
          {checkinLine ? (
            <p role="status" className="mt-1 text-[11px] tabular-nums text-slate-500 dark:text-slate-400">
              {checkinLine}
            </p>
          ) : null}
          {refresh.startError || checkin.startError ? (
            <p role="alert" className="mt-2 text-[11px] text-rose-600 dark:text-rose-400">
              {refresh.startError ?? checkin.startError}
            </p>
          ) : null}
        </section>

        <footer className="flex items-center gap-1.5 rounded-b-2xl border-t border-slate-100 px-5 py-3 dark:border-slate-800">
          <Button
            size="sm"
            variant="ghost"
            loading={refresh.isRunning}
            onClick={() => refresh.start(account.id)}
            aria-label={`刷新 ${displayName} 的积分`}
            title="刷新积分"
          >
            {refresh.isRunning ? <IconSpinner /> : <IconRefresh />}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            loading={checkin.isRunning}
            disabled={account.checkedInToday}
            onClick={() => checkin.start(account.id)}
            aria-label={
              account.checkedInToday ? `${displayName} 今日已签到` : `签到 ${displayName}`
            }
            title={account.checkedInToday ? '今日已签到，无需重复签到' : '立即签到'}
            data-testid={`checkin-${account.id}`}
            data-checked-in={account.checkedInToday ? 'true' : 'false'}
          >
            {checkin.isRunning ? <IconSpinner /> : <IconCheck />}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="ml-auto text-slate-400 hover:text-rose-600 dark:hover:text-rose-400"
            onClick={() => onDelete(account)}
            aria-label={`删除 ${displayName}`}
            title="删除账号"
          >
            <IconTrash />
          </Button>
        </footer>
      </article>

      <Dialog
        open={logoutTarget !== null}
        onClose={closeLogout}
        title={logoutTarget ? `退出 ${CLIENT_LABEL[logoutTarget]} 登录？` : '退出登录'}
        dismissible={!logout.isPending}
        footer={
          <>
            <Button
              variant="secondary"
              onClick={closeLogout}
              disabled={logout.isPending}
              data-testid="logout-cancel"
            >
              取消
            </Button>
            <Button
              variant="danger"
              onClick={() => {
                if (logoutTarget) logout.mutate(logoutTarget)
              }}
              loading={logout.isPending}
              data-testid="logout-confirm"
            >
              确认退出
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <p className="text-sm leading-relaxed text-slate-600 dark:text-slate-300">
            只清除该应用保存在本机的登录态，不删除 OFA 账号。应用运行中需先退出。
          </p>
          <dl className="grid grid-cols-2 gap-2 rounded-lg border border-slate-200 px-3 py-2 text-xs dark:border-slate-800">
            <div>
              <dt className="text-slate-400 dark:text-slate-500">账号</dt>
              <dd className="mt-0.5 truncate font-medium text-slate-700 dark:text-slate-200">
                {displayName}
              </dd>
            </div>
            <div>
              <dt className="text-slate-400 dark:text-slate-500">客户端</dt>
              <dd className="mt-0.5 truncate font-medium text-slate-700 dark:text-slate-200">
                {logoutTarget ? CLIENT_LABEL[logoutTarget] : '—'}
              </dd>
            </div>
          </dl>
          {logoutError ? (
            <p
              role="alert"
              data-testid="logout-error"
              className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:bg-rose-500/10 dark:text-rose-300"
            >
              {logoutError}
            </p>
          ) : null}
        </div>
      </Dialog>

      <CreditPackagesDialog
        open={packagesOpen}
        onClose={() => setPackagesOpen(false)}
        accountName={displayName}
        packages={packages}
        nowMs={now}
      />
    </>
  )
}

