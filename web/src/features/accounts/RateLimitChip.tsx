import { useNow } from '../../lib/clock'
import { cn } from '../../lib/cn'
import type { RateLimitEntry } from '../../lib/types'
import { IconGauge } from '../../app/ui/icons'
import { activeRateLimits, rateLimitLines } from './rate-limits'

export interface RateLimitChipProps {
  entries?: RateLimitEntry[]
  className?: string
}

/**
 * 模型限额 chip：只在有“尚未恢复”的条目时渲染。
 *
 * - 数量 >1 时显示角标，单个受限模型不占额外宽度；
 * - hover 按恢复时间升序展示 `模型 · 2h14m 后恢复（17:59）`；
 * - 本地每秒判定一次，跨过 resetAt 的条目自动消失，不依赖后端刷新。
 */
export function RateLimitChip({ entries, className }: RateLimitChipProps) {
  if (!entries || entries.length === 0) return null
  return <ActiveRateLimitChip entries={entries} className={className} />
}

function ActiveRateLimitChip({ entries, className }: { entries: RateLimitEntry[]; className?: string }) {
  const now = useNow()
  const active = activeRateLimits(entries, now)
  if (active.length === 0) return null
  const lines = rateLimitLines(entries, now)
  const label = `模型限额：${lines.join('；')}`

  return (
    <span className={cn('group/limit relative inline-flex', className)}>
      <span
        role="status"
        data-testid="rate-limit-chip"
        aria-label={label}
        title={lines.join('\n')}
        className="inline-flex h-5 items-center gap-0.5 rounded-md bg-amber-50 px-1 text-[11px] font-medium text-amber-700 ring-1 ring-inset ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30"
      >
        <IconGauge className="h-3.5 w-3.5" />
        {active.length > 1 ? (
          <span data-testid="rate-limit-count" className="tabular-nums">
            {active.length}
          </span>
        ) : null}
      </span>
      <span
        role="tooltip"
        data-testid="rate-limit-tooltip"
        className="pointer-events-none absolute left-0 top-full z-30 mt-1.5 hidden w-max max-w-[280px] flex-col gap-0.5 whitespace-nowrap rounded-md border border-slate-200 bg-white px-2 py-1.5 text-[10px] leading-4 text-slate-600 shadow-lg group-hover/limit:flex dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
      >
        {lines.map((line) => (
          <span key={line}>{line}</span>
        ))}
      </span>
    </span>
  )
}
