import { cn } from '../../../lib/cn'
import { formatShare } from '../presentation'
import type { KeyStatRow, ModelStatRow, StatsDailyPoint } from '../../../lib/types'
import TrendChart from './TrendChart'

export interface StatsChartsProps {
  daily: StatsDailyPoint[]
  models: ModelStatRow[]
  keys: KeyStatRow[]
}

interface BarRow {
  label: string
  value: number
  share: number
  hint?: string
}

function BarList({ rows, empty }: { rows: BarRow[]; empty: string }) {
  if (rows.length === 0) {
    return <p className="text-xs text-slate-400 dark:text-slate-500">{empty}</p>
  }
  return (
    <ul className="space-y-2">
      {rows.map((row) => (
        <li key={row.label} className="text-xs">
          <div className="flex items-center justify-between gap-2">
            <span className="min-w-0 truncate text-slate-600 dark:text-slate-300" title={row.label}>
              {row.label}
            </span>
            <span className="shrink-0 tabular-nums text-slate-400 dark:text-slate-500">
              {row.value.toLocaleString('en-US')} · {formatShare(row.share)}
            </span>
          </div>
          <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
            <div
              className={cn('h-full rounded-full bg-indigo-500/80 dark:bg-indigo-400/80')}
              style={{ width: `${Math.min(100, Math.max(2, row.share * 100))}%` }}
            />
          </div>
        </li>
      ))}
    </ul>
  )
}

/** 统计页图表集合：趋势 + 模型/密钥分布，整体懒加载。 */
export default function StatsCharts({ daily, models, keys }: StatsChartsProps) {
  const points = daily.map((point) => ({
    label: point.day.slice(5),
    requests: point.requests,
    tokens: point.tokens,
  }))
  const modelRows: BarRow[] = models.slice(0, 8).map((model) => ({
    label: model.model || '（未知模型）',
    value: model.requests,
    share: model.share,
  }))
  const keyRows: BarRow[] = keys.slice(0, 8).map((key) => ({
    label: key.name || key.prefix || '未归属（前置拒绝）',
    value: key.requests,
    share: keys.reduce((acc, item) => acc + item.requests, 0) > 0
      ? key.requests / keys.reduce((acc, item) => acc + item.requests, 0)
      : 0,
  }))

  return (
    <div className="space-y-4" data-testid="stats-charts">
      <section className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">每日趋势</h2>
        <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">
          来自 usage_daily；前置拒绝（401/403/429）也计入请求数
        </p>
        <div className="mt-3">
          <TrendChart points={points} />
        </div>
      </section>

      <div className="grid gap-4 lg:grid-cols-2">
        <section className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
          <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">模型分布</h2>
          <div className="mt-3">
            <BarList rows={modelRows} empty="还没有模型维度的用量" />
          </div>
        </section>

        <section className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
          <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">密钥分布</h2>
          <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">
            “未归属”是前置拒绝的请求（keyId 为 null）
          </p>
          <div className="mt-3">
            <BarList rows={keyRows} empty="还没有密钥维度的用量" />
          </div>
        </section>
      </div>
    </div>
  )
}
