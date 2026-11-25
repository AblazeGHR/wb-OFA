import { lazy, Suspense, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { describeError } from '../../lib/api'
import type { StatsWindow } from '../../lib/types'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { Skeleton } from '../../app/ui/Skeleton'
import { IconAlert, IconRefresh, IconStats } from '../../app/ui/icons'
import {
  statsQueryKey,
  useStatsDaily,
  useStatsKeys,
  useStatsModels,
  useStatsOverview,
} from '../../features/gateway/queries'
import { formatRate } from '../../features/gateway/presentation'

const StatsCharts = lazy(() => import('../../features/gateway/charts/StatsCharts'))

const DAY_OPTIONS = [7, 14, 30] as const

function Metric({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-xl border border-slate-200 px-3 py-2 dark:border-slate-800">
      <div className="text-sm font-semibold tabular-nums text-slate-900 dark:text-slate-100">{value}</div>
      <div className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">{label}</div>
      {hint ? <div className="mt-0.5 text-[10px] text-slate-400 dark:text-slate-500">{hint}</div> : null}
    </div>
  )
}

function WindowCard({ title, window }: { title: string; window: StatsWindow }) {
  const latency =
    window.firstTokenMs.p50 === null && window.firstTokenMs.p95 === null
      ? '—'
      : `${window.firstTokenMs.p50 ?? '—'} / ${window.firstTokenMs.p95 ?? '—'} ms`
  return (
    <section
      data-testid={`stats-window-${title}`}
      className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
    >
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{title}</h2>
        <Badge tone={window.errors > 0 ? 'warning' : 'success'}>{formatRate(window.errorRate)} 错误率</Badge>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Metric label="请求数" value={window.requests.toLocaleString('en-US')} hint="含前置拒绝" />
        <Metric label="Tokens" value={window.tokens.toLocaleString('en-US')} hint={`${window.tokensIn} 进 / ${window.tokensOut} 出`} />
        <Metric label="积分" value={window.credits.toLocaleString('en-US')} />
        <Metric
          label="错误"
          value={`${window.errors} / ${window.logRequests}`}
          hint={`基于 request_logs（${window.logRequests} 条）`}
        />
        <Metric label="首字 P50 / P95" value={latency} hint={`样本 ${window.firstTokenMs.count}`} />
        <Metric label="首字最大" value={window.firstTokenMs.max === null ? '—' : `${window.firstTokenMs.max} ms`} />
      </div>
    </section>
  )
}

/** 统计页：今日/7 日概览 + 每日趋势 + 模型/密钥分布（图表懒加载）。 */
export default function StatsPage() {
  const [days, setDays] = useState<number>(14)
  const overview = useStatsOverview()
  const daily = useStatsDaily(days)
  const models = useStatsModels()
  const keys = useStatsKeys()
  const queryClient = useQueryClient()

  const refreshing =
    overview.isFetching || daily.isFetching || models.isFetching || keys.isFetching
  const error = overview.error ?? daily.error ?? models.error ?? keys.error
  const isError = overview.isError || daily.isError || models.isError || keys.isError

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: statsQueryKey })
  }

  const windows = overview.data
  const hasData =
    (windows?.today.requests ?? 0) > 0 ||
    (windows?.last7Days.requests ?? 0) > 0 ||
    (models.data?.models.length ?? 0) > 0 ||
    (keys.data?.keys.length ?? 0) > 0

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">统计</h1>
            {windows ? <Badge tone="neutral">{windows.today.requests} 今日请求</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            请求数含 401/403/429 前置拒绝；成功率请用日志条数与错误数计算
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1" role="group" aria-label="趋势窗口">
            {DAY_OPTIONS.map((option) => (
              <button
                key={option}
                type="button"
                aria-pressed={days === option}
                onClick={() => setDays(option)}
                data-testid={`stats-days-${option}`}
                className={
                  days === option
                    ? 'rounded-md bg-indigo-600 px-2.5 py-1 text-xs text-white'
                    : 'rounded-md px-2.5 py-1 text-xs text-slate-500 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800'
                }
              >
                {option} 天
              </button>
            ))}
          </div>
          <Button variant="secondary" loading={refreshing} onClick={refresh} data-testid="stats-refresh">
            <IconRefresh />
            刷新
          </Button>
        </div>
      </div>

      {isError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <span className="flex items-center gap-2">
            <IconAlert className="h-4 w-4 shrink-0" />
            无法加载统计：{describeError(error)}
          </span>
          <Button size="sm" variant="secondary" onClick={refresh}>
            重试
          </Button>
        </div>
      ) : null}

      {overview.isPending ? (
        <div className="grid gap-3 lg:grid-cols-2" aria-busy="true" aria-label="正在加载统计">
          <Skeleton className="h-40 w-full rounded-2xl" />
          <Skeleton className="h-40 w-full rounded-2xl" />
        </div>
      ) : null}

      {windows ? (
        <div className="grid gap-3 lg:grid-cols-2">
          <WindowCard title="今日" window={windows.today} />
          <WindowCard title="近 7 日" window={windows.last7Days} />
        </div>
      ) : null}

      {!overview.isPending && !hasData ? (
        <div
          data-testid="stats-empty"
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-16 text-center dark:border-slate-700 dark:bg-slate-900/40"
        >
          <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500">
            <IconStats className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-sm font-semibold text-slate-900 dark:text-slate-100">还没有用量数据</h2>
          <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            通过 /v1/* 发起请求后，这里会出现请求数、token、积分与延迟分布。
          </p>
        </div>
      ) : null}

      {hasData ? (
        <Suspense
          fallback={
            <div className="space-y-3">
              <Skeleton className="h-56 w-full rounded-2xl" />
              <div className="grid gap-3 lg:grid-cols-2">
                <Skeleton className="h-40 w-full rounded-2xl" />
                <Skeleton className="h-40 w-full rounded-2xl" />
              </div>
            </div>
          }
        >
          <StatsCharts
            daily={daily.data?.days ?? []}
            models={models.data?.models ?? []}
            keys={keys.data?.keys ?? []}
          />
        </Suspense>
      ) : null}
    </div>
  )
}
