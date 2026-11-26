import { cn } from '../../lib/cn'
import { formatCreditAmount, formatDateTime } from '../../lib/format'
import type { CreditPackage } from '../../lib/types'
import { Dialog } from '../../app/ui/Dialog'
import { Button } from '../../app/ui/Button'
import { packageExpiryState, packagePercent, packageUsed } from './presentation'

function expiryLabel(pkg: CreditPackage, nowMs: number): string {
  if (packageExpiryState(pkg, nowMs) === 'expired') return '已到期'
  return pkg.expireAt ? formatDateTime(pkg.expireAt) : '长期有效'
}

/** 单个积分包：左胶囊剩余积分 + 名称，右到期时间，下方 h-1 进度条。 */
export function CreditPackageRow({
  pkg,
  nowMs,
  index,
  testIdPrefix = 'credit-package',
}: {
  pkg: CreditPackage
  nowMs: number
  index: number
  testIdPrefix?: string
}) {
  const state = packageExpiryState(pkg, nowMs)
  const percent = packagePercent(pkg)
  const label = typeof pkg.label === 'string' ? pkg.label.trim() || '积分包' : '积分包'
  const expiry = expiryLabel(pkg, nowMs)
  const used = packageUsed(pkg)

  return (
    <div
      data-testid={`${testIdPrefix}-${index}`}
      data-state={state}
      title={`${label} · 剩余 ${formatCreditAmount(pkg.remaining)} / ${formatCreditAmount(pkg.capacity)} · 已用 ${formatCreditAmount(used)} · ${expiry}`}
    >
      <div className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-3 text-xs">
        <span className="rounded-lg bg-slate-100/80 px-2 py-1 font-medium tabular-nums text-slate-700 dark:bg-slate-800/80 dark:text-slate-200">
          {formatCreditAmount(pkg.remaining)} 积分
        </span>
        <span className="min-w-0">
          <span className="block truncate text-slate-500 dark:text-slate-400">{label}</span>
          <span className="block truncate text-[10px] text-slate-400 dark:text-slate-500">
            已用 {formatCreditAmount(used)}
          </span>
        </span>
        <span
          className={cn(
            'whitespace-nowrap tabular-nums',
            state === 'expired'
              ? 'text-rose-600 dark:text-rose-400'
              : state === 'expiring'
                ? 'text-amber-600 dark:text-amber-400'
                : 'text-slate-500 dark:text-slate-400',
          )}
        >
          {expiry}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={`${label} 剩余 ${percent.toFixed(0)}%`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(percent)}
        className="mt-1.5 h-1 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800"
      >
        <div
          className={cn(
            'h-full rounded-full transition-[width] duration-500',
            state === 'expired'
              ? 'bg-rose-500 dark:bg-rose-400'
              : state === 'expiring'
                ? 'bg-amber-500 dark:bg-amber-400'
                : 'bg-indigo-500 dark:bg-indigo-400',
          )}
          style={{ width: `${percent}%` }}
        />
      </div>
    </div>
  )
}

export interface CreditPackagesDialogProps {
  open: boolean
  onClose: () => void
  accountName: string
  packages: CreditPackage[]
  nowMs: number
}

/** 全部积分包弹窗：按到期升序列出（不丢弃已用完/已到期的包）。 */
export function CreditPackagesDialog({
  open,
  onClose,
  accountName,
  packages,
  nowMs,
}: CreditPackagesDialogProps) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="全部积分包"
      description={`${accountName} · 共 ${packages.length} 个积分包`}
      footer={
        <Button size="sm" variant="secondary" onClick={onClose} data-testid="credit-packages-close">
          关闭
        </Button>
      }
    >
      {packages.length === 0 ? (
        <p className="py-6 text-center text-sm text-slate-500 dark:text-slate-400">
          当前没有可展示的积分包。
        </p>
      ) : (
        <div className="max-h-[60vh] space-y-3 overflow-y-auto pr-1 scrollbar-thin">
          {packages.map((pkg, index) => (
            <CreditPackageRow
              key={`${pkg.label}-${pkg.expireAt ?? 'none'}-${index}`}
              pkg={pkg}
              nowMs={nowMs}
              index={index}
              testIdPrefix="credit-package-dialog"
            />
          ))}
        </div>
      )}
    </Dialog>
  )
}
