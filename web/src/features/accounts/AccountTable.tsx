import { useRef, useState } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { useNow } from '../../lib/clock'
import { cn } from '../../lib/cn'
import {
  formatCreditAmount,
  formatCreditsAge,
  formatDateTime,
  statusLabel,
  variantLabel,
} from '../../lib/format'
import type { Account } from '../../lib/types'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { IconArrowRight, IconCheck, IconDownload, IconRefresh, IconSpinner, IconTrash } from '../../app/ui/icons'
import { CreditPackagesDialog } from './CreditPackages'
import { sortedCreditPackages, statusTone } from './presentation'
import { useAccountJob } from '../jobs/useAccountJob'

/** 表头与行共用同一套网格，改列宽只改这一处。 */
export const TABLE_GRID =
  'grid grid-cols-[minmax(150px,2.2fr)_84px_100px_minmax(112px,1.2fr)_104px_132px_104px_132px] items-center gap-3 px-4'

const ROW_HEIGHT = 64
/** 超过 100 行启用虚拟滚动（ARCHITECTURE §5）。 */
const VIRTUALIZE_THRESHOLD = 100

const COLUMNS = ['账号', '版本', '状态', '积分', '最近到期', '数据时间', '最后签到', '操作'] as const

interface RowProps {
  account: Account
  onDelete: (account: Account) => void
  onBrowsePackages: (account: Account) => void
  onExport: (account: Account) => void
}

function AccountTableRow({ account, onDelete, onBrowsePackages, onExport }: RowProps) {
  const now = useNow()
  const refresh = useAccountJob('credits')
  const checkin = useAccountJob('checkin')
  const busy = refresh.isRunning || checkin.isRunning
  const credits = account.credits
  const needsAttention = !credits || credits.stale || Boolean(credits.error)

  return (
    <div
      role="row"
      data-testid={`account-row-${account.id}`}
      className={cn(
        TABLE_GRID,
        'h-16 border-t border-slate-100 text-sm dark:border-slate-800',
        busy && 'bg-indigo-50/40 dark:bg-indigo-500/5',
      )}
    >
      <div role="cell" className="min-w-0">
        <div className="truncate font-medium text-slate-900 dark:text-slate-100">
          {account.nickname || '未命名账号'}
        </div>
        <div className="truncate font-mono text-[11px] text-slate-400 dark:text-slate-500">
          {account.uidMasked || account.id}
        </div>
      </div>

      <div role="cell">
        <Badge tone={account.variant === 'cn' ? 'info' : 'neutral'}>
          {variantLabel(account.variant)}
        </Badge>
      </div>

      <div role="cell">
        <Badge tone={statusTone(account.status)}>{statusLabel(account.status)}</Badge>
      </div>

      <div role="cell" className="min-w-0">
        <div className="truncate text-[13px] font-medium tabular-nums text-slate-700 dark:text-slate-200">
          {formatCreditAmount(credits?.remaining)}
        </div>
        {credits ? (
          <button
            type="button"
            data-testid={`open-packages-${account.id}`}
            onClick={() => onBrowsePackages(account)}
            className="inline-flex max-w-full items-center gap-0.5 truncate text-[10px] text-indigo-600 transition-colors hover:text-indigo-500 dark:text-indigo-300 dark:hover:text-indigo-200"
          >
            {credits.packages?.length ?? 0} 个积分包
            <IconArrowRight className="h-3 w-3 shrink-0" />
          </button>
        ) : (
          <div className="truncate text-[10px] text-slate-400 dark:text-slate-500">未查询</div>
        )}
      </div>

      <div role="cell" className="truncate tabular-nums text-slate-500 dark:text-slate-400">
        {formatDateTime(credits?.soonestExpireAt ?? null)}
      </div>

      <div
        role="cell"
        title={credits?.error ?? undefined}
        className={cn(
          'truncate tabular-nums',
          needsAttention
            ? 'text-amber-600 dark:text-amber-400'
            : 'text-slate-500 dark:text-slate-400',
        )}
      >
        {formatCreditsAge(credits, now)}
      </div>

      <div
        role="cell"
        className={cn(
          'flex min-w-0 items-center gap-1 truncate tabular-nums',
          account.checkedInToday
            ? 'text-emerald-600 dark:text-emerald-400'
            : 'text-slate-500 dark:text-slate-400',
        )}
      >
        {account.checkedInToday ? (
          <>
            <IconCheck className="h-3.5 w-3.5 shrink-0" strokeWidth={2.4} />
            <span className="truncate">今日已签到</span>
          </>
        ) : account.lastCheckinAt ? (
          <span className="truncate">{formatDateTime(account.lastCheckinAt)}</span>
        ) : (
          '未签到'
        )}
      </div>

      <div role="cell" className="flex items-center justify-end gap-0.5">
        <Button
          size="sm"
          variant="ghost"
          loading={refresh.isRunning}
          aria-label={`刷新 ${account.nickname || account.id} 的积分`}
          title="刷新积分"
          onClick={() => refresh.start(account.id)}
        >
          {refresh.isRunning ? <IconSpinner /> : <IconRefresh />}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          loading={checkin.isRunning}
          disabled={account.checkedInToday}
          aria-label={
            account.checkedInToday
              ? `${account.nickname || account.id} 今日已签到`
              : `签到 ${account.nickname || account.id}`
          }
          title={account.checkedInToday ? '今日已签到，无需重复签到' : '立即签到'}
          data-testid={`checkin-${account.id}`}
          data-checked-in={account.checkedInToday ? 'true' : 'false'}
          onClick={() => checkin.start(account.id)}
        >
          {checkin.isRunning ? <IconSpinner /> : <IconCheck />}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          aria-label={`导出 ${account.nickname || account.id} 的凭据`}
          title="导出凭据"
          data-testid={`export-account-${account.id}`}
          onClick={() => onExport(account)}
        >
          <IconDownload />
        </Button>
        <Button
          size="sm"
          variant="ghost"
          aria-label={`删除 ${account.nickname || account.id}`}
          title="删除账号"
          onClick={() => onDelete(account)}
        >
          <IconTrash />
        </Button>
      </div>
    </div>
  )
}

function TableHeader() {
  return (
    <div
      role="row"
      className={cn(
        TABLE_GRID,
        'sticky top-0 z-10 h-10 border-b border-slate-200 bg-slate-50/95 text-xs font-medium text-slate-500 backdrop-blur dark:border-slate-800 dark:bg-slate-900/95 dark:text-slate-400',
      )}
    >
      {COLUMNS.map((column) => (
        <div key={column} role="columnheader" className="truncate">
          {column}
        </div>
      ))}
    </div>
  )
}

export interface AccountTableProps {
  accounts: Account[]
  onDelete: (account: Account) => void
  onExport: (account: Account) => void
}

/** 表格视图；行数超过 100 时自动切到 @tanstack/react-virtual。 */
export function AccountTable({ accounts, onDelete, onExport }: AccountTableProps) {
  const parentRef = useRef<HTMLDivElement>(null)
  const [packagesAccount, setPackagesAccount] = useState<Account | null>(null)
  const now = useNow()
  const virtualize = accounts.length > VIRTUALIZE_THRESHOLD

  const virtualizer = useVirtualizer({
    count: virtualize ? accounts.length : 0,
    getScrollElement: () => parentRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 10,
  })

  return (
    <div
      role="table"
      aria-rowcount={accounts.length}
      aria-label="账号列表"
      className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-900"
    >
      <div
        ref={parentRef}
        className="max-h-[calc(100vh-16rem)] overflow-auto scrollbar-thin"
        data-testid="account-table-scroll"
      >
        <div className="min-w-[1040px]">
          <TableHeader />

          {virtualize ? (
            <div style={{ height: virtualizer.getTotalSize() }} className="relative">
              {virtualizer.getVirtualItems().map((virtualItem) => {
                const account = accounts[virtualItem.index]
                return (
                  <div
                    key={account.id}
                    className="absolute inset-x-0 top-0"
                    style={{ height: virtualItem.size, transform: `translateY(${virtualItem.start}px)` }}
                  >
                    <AccountTableRow
                      account={account}
                      onDelete={onDelete}
                      onBrowsePackages={setPackagesAccount}
                      onExport={onExport}
                    />
                  </div>
                )
              })}
            </div>
          ) : (
            accounts.map((account) => (
              <AccountTableRow
                key={account.id}
                account={account}
                onDelete={onDelete}
                onBrowsePackages={setPackagesAccount}
                onExport={onExport}
              />
            ))
          )}
        </div>
      </div>

      <CreditPackagesDialog
        open={packagesAccount !== null}
        onClose={() => setPackagesAccount(null)}
        accountName={packagesAccount?.nickname || packagesAccount?.uidMasked || '未命名账号'}
        packages={sortedCreditPackages(packagesAccount?.credits ?? null)}
        nowMs={now}
      />
    </div>
  )
}
