import { useNow } from '../../lib/clock'
import { cn } from '../../lib/cn'
import { creditsPercent, formatCredits, formatCreditsAge, formatDateTime } from '../../lib/format'
import type { Account } from '../../lib/types'

/** 积分进度条 + 关键时间；卡片与表格共用同一套数据口径。 */
export function CreditsMeter({ account }: { account: Account }) {
  const now = useNow()
  const credits = account.credits
  const percent = creditsPercent(credits)
  const age = formatCreditsAge(credits, now)
  const needsAttention = !credits || credits.stale || Boolean(credits.error)

  return (
    <div className="mt-4">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-lg font-semibold tabular-nums text-slate-900 dark:text-slate-100">
          {formatCredits(credits)}
        </span>
        <span className="text-[11px] text-slate-400 dark:text-slate-500">剩余 / 总额</span>
      </div>

      <div
        className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800"
        role="img"
        aria-label={`积分剩余 ${percent.toFixed(0)}%`}
      >
        <div
          className={cn(
            'h-full rounded-full transition-[width] duration-500',
            needsAttention
              ? 'bg-amber-500 dark:bg-amber-400'
              : 'bg-indigo-500 dark:bg-indigo-400',
          )}
          style={{ width: `${percent}%` }}
        />
      </div>

      <dl className="mt-3 space-y-1.5 text-xs">
        <div className="flex items-center justify-between gap-2">
          <dt className="text-slate-400 dark:text-slate-500">最近到期</dt>
          <dd className="tabular-nums text-slate-600 dark:text-slate-300">
            {formatDateTime(credits?.soonestExpireAt ?? null)}
          </dd>
        </div>
        <div className="flex items-center justify-between gap-2">
          <dt className="text-slate-400 dark:text-slate-500">数据时间</dt>
          <dd
            className={cn(
              'tabular-nums',
              needsAttention
                ? 'text-amber-600 dark:text-amber-400'
                : 'text-slate-600 dark:text-slate-300',
            )}
            title={credits?.error ?? undefined}
          >
            {age}
          </dd>
        </div>
      </dl>
    </div>
  )
}
