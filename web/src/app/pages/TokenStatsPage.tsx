import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { describeError, isUnauthorized } from '../../lib/api'
import { useNow } from '../../lib/clock'
import { formatDateTime, formatRelative } from '../../lib/format'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Skeleton } from '../ui/Skeleton'
import { useToast } from '../ui/toast'
import { IconAlert, IconRefresh, IconStats } from '../ui/icons'
import { useJobPolling } from '../../features/jobs/useJobPolling'
import { isTerminalJobStatus } from '../../lib/format'
import {
  aggregateByModel,
  aggregateBySource,
  cacheAgeLabel,
  formatHitRate,
  formatTokenCount,
  scanSummary,
  sourceTone,
  tokenSourceLabel,
} from '../../features/tokenstats/presentation'
import {
  useInvalidateTokenStats,
  useRefreshTokenStats,
  useTokenStatsDaily,
  useTokenStatsOverview,
  useTokenStatsProjects,
  useTokenStatsSessions,
  useTokenStatsStatus,
} from '../../features/tokenstats/queries'
import { AdminTokenPrompt } from '../../features/system/AdminTokenPrompt'

const TrendChart = lazy(() => import('../../features/gateway/charts/TrendChart'))

const DAY_OPTIONS = [7, 30, 90] as const

function Metric({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-xl border border-slate-200 px-3 py-2 dark:border-slate-800">
      <div className="text-sm font-semibold tabular-nums text-slate-900 dark:text-slate-100">{value}</div>
      <div className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">{label}</div>
      {hint ? <div className="mt-0.5 text-[10px] text-slate-400 dark:text-slate-500">{hint}</div> : null}
    </div>
  )
}

/** 本机 Token 统计：只读扫描结果、扫描状态与手动刷新（202 + job 轮询）。 */
export default function TokenStatsPage() {
  const [days, setDays] = useState<number>(30)
  const [sourceFilter, setSourceFilter] = useState('')
  const [modelFilter, setModelFilter] = useState('')
  const now = useNow()
  const toast = useToast()

  const status = useTokenStatsStatus()
  const overview = useTokenStatsOverview(days)
  const daily = useTokenStatsDaily(days)
  const sessions = useTokenStatsSessions()
  const projects = useTokenStatsProjects()
  const refresh = useRefreshTokenStats()
  const invalidate = useInvalidateTokenStats()
  const [jobId, setJobId] = useState<string | null>(null)
  const jobQuery = useJobPolling(jobId)
  const job = jobQuery.data ?? null
  const settledRef = useRef<string | null>(null)

  useEffect(() => {
    if (!job || !isTerminalJobStatus(job.status)) return
    if (settledRef.current === job.id) return
    settledRef.current = job.id
    void invalidate()
    if (job.status === 'done') toast.push('本机会话扫描完成', 'success')
    else toast.push(`${job.message || '扫描失败'}`, 'error')
  }, [job, invalidate, toast])

  const totals = overview.data?.totals
  const scanning = status.data?.scanning === true || (job !== null && !isTerminalJobStatus(job.status))
  const error = status.error ?? overview.error ?? daily.error ?? sessions.error ?? projects.error
  const isError = status.isError || overview.isError || daily.isError || sessions.isError || projects.isError
  const unauthorized = isUnauthorized(error)

  // 来源/模型筛选只重算展示，不新增请求：bySource/byModel 来自已有的 daily 数据。
  const filteredTotals = useMemo(() => {
    const rows = daily.data?.days
    if (!rows || rows.length === 0) return null
    if (sourceFilter) return aggregateBySource(rows, sourceFilter)
    if (modelFilter) return aggregateByModel(rows, modelFilter)
    return null
  }, [daily.data, sourceFilter, modelFilter])

  const displayTotals = filteredTotals ?? totals
  const modelRows = modelFilter
    ? (overview.data?.models ?? []).filter((row) => row.key === modelFilter)
    : (overview.data?.models ?? [])
  const sessionRows = sourceFilter
    ? (sessions.data?.sessions ?? []).filter((row) => row.source === sourceFilter)
    : (sessions.data?.sessions ?? [])
  const trendRows = daily.data?.days ?? []
  const trendPoints = trendRows.map((row) => {
    const counts = sourceFilter
      ? row.bySource?.[sourceFilter]
      : modelFilter
        ? row.byModel?.[modelFilter]
        : row
    return {
      label: row.date.slice(5),
      requests: counts?.records ?? 0,
      tokens: counts?.total ?? 0,
    }
  })

  const start = () => {
    refresh.mutate(undefined, {
      onSuccess: (accepted) => {
        if (accepted.jobId) {
          settledRef.current = null
          setJobId(accepted.jobId)
        } else {
          void invalidate()
        }
      },
      onError: (refreshError) => toast.push(describeError(refreshError), 'error'),
    })
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">Token 统计</h1>
            <Badge tone={status.data?.ready ? 'success' : 'neutral'}>
              {status.data?.ready ? '已就绪' : '缓存为空'}
            </Badge>
            {scanning ? <Badge tone="warning">扫描中</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            {status.data?.generatedAt
              ? `数据时间 ${formatRelative(status.data.generatedAt, now)} · `
              : ''}
            只读扫描本机会话，不写客户端、不缓存正文
          </p>
        </div>

        <div className="flex items-center gap-2">
          <div className="flex items-center gap-1" role="group" aria-label="统计窗口">
            {DAY_OPTIONS.map((option) => (
              <button
                key={option}
                type="button"
                aria-pressed={days === option}
                onClick={() => setDays(option)}
                data-testid={`token-days-${option}`}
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
          <Button
            variant="secondary"
            loading={refresh.isPending || scanning}
            onClick={start}
            data-testid="token-refresh"
          >
            <IconRefresh />
            重新扫描
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2" data-testid="token-filters">
        <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
          来源
          <select
            value={sourceFilter}
            onChange={(event) => {
              setSourceFilter(event.target.value)
              setModelFilter('')
            }}
            aria-label="筛选来源"
            data-testid="token-source-filter"
            className="h-8 rounded-lg border border-slate-200 bg-white px-2 text-xs text-slate-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
          >
            <option value="">全部来源</option>
            {(overview.data?.sources ?? []).map((source) => (
              <option key={source.key} value={source.key}>
                {tokenSourceLabel(source.key)}
              </option>
            ))}
          </select>
        </label>

        <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
          模型 Top
          <select
            value={modelFilter}
            onChange={(event) => {
              setModelFilter(event.target.value)
              setSourceFilter('')
            }}
            aria-label="筛选模型 Top"
            data-testid="token-model-filter"
            className="h-8 rounded-lg border border-slate-200 bg-white px-2 text-xs text-slate-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
          >
            <option value="">全部模型</option>
            {(overview.data?.models ?? []).map((model) => (
              <option key={model.key} value={model.key}>
                {model.key}
              </option>
            ))}
          </select>
        </label>

        {sourceFilter || modelFilter ? (
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              setSourceFilter('')
              setModelFilter('')
            }}
            data-testid="token-clear-filter"
          >
            清除筛选
          </Button>
        ) : null}
        {filteredTotals ? (
          <span className="text-[11px] text-slate-400 dark:text-slate-500">
            按窗口内 {sourceFilter ? 'bySource' : 'byModel'} 汇总
          </span>
        ) : null}
      </div>

      {isError ? (
        <div
          role="alert"
          className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2">
              <IconAlert className="h-4 w-4 shrink-0" />
              无法加载 token 统计：{describeError(error)}
            </span>
            <Button size="sm" variant="secondary" onClick={() => void status.refetch()}>
              重试
            </Button>
          </div>
          {unauthorized ? <AdminTokenPrompt onRetried={() => void status.refetch()} /> : null}
        </div>
      ) : null}

      {refresh.isError ? (
        <div
          role="alert"
          data-testid="token-refresh-error"
          className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
        >
          无法开始扫描：{describeError(refresh.error)}
        </div>
      ) : null}

      {status.isPending ? (
        <div className="space-y-3" aria-busy="true" aria-label="正在加载扫描状态">
          <Skeleton className="h-24 w-full rounded-2xl" />
          <Skeleton className="h-32 w-full rounded-2xl" />
        </div>
      ) : null}

      {status.data ? (
        <section
          data-testid="token-status"
          className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
        >
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Metric
              label="缓存"
              value={status.data.cache.exists ? formatBytesLabel(status.data.cache.sizeBytes) : '不存在'}
              hint={`更新于 ${cacheAgeLabel(status.data.cache.ageSec)}`}
            />
            <Metric label="最近扫描" value={scanSummary(status.data.lastScan as unknown as Record<string, unknown> | null)} />
            <Metric label="已索引文件" value={`${status.data.files ?? 0}`} hint={`会话记录 ${totals?.records ?? 0}`} />
            <Metric
              label="扫描状态"
              value={scanning ? '扫描中…' : '空闲'}
              hint={status.data.lastError ? `错误：${status.data.lastError}` : undefined}
            />
          </div>

          <div className="mt-3">
            <h2 className="text-xs font-medium text-slate-500 dark:text-slate-400">来源</h2>
            <ul className="mt-1 space-y-1 text-[11px]">
              {status.data.sources.map((source) => (
                <li key={source.key} className="flex flex-wrap items-center gap-2">
                  <Badge tone={sourceTone(source.supported)}>
                    {source.supported ? '可用' : '无数据'}
                  </Badge>
                  <span className="text-slate-700 dark:text-slate-200">{tokenSourceLabel(source.key)}</span>
                  <span className="tabular-nums text-slate-400 dark:text-slate-500">
                    {source.files} 文件 / {source.records} 记录
                  </span>
                  {source.reason ? (
                    <span className="text-slate-400 dark:text-slate-500">（{source.reason}）</span>
                  ) : null}
                </li>
              ))}
            </ul>
          </div>
        </section>
      ) : null}

      {job ? (
        <div
          role="status"
          data-testid="token-scan-job"
          className="rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs dark:border-slate-800 dark:bg-slate-900"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="truncate text-slate-600 dark:text-slate-300">{job.message || '扫描本地会话'}</span>
            <span className="tabular-nums text-slate-400 dark:text-slate-500">{job.progress}%</span>
          </div>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
            <div className="h-full rounded-full bg-indigo-500" style={{ width: `${Math.min(100, job.progress)}%` }} />
          </div>
        </div>
      ) : null}

      {overview.data ? (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Metric label="总 tokens" value={formatTokenCount(displayTotals?.total)} />
            <Metric label="输入" value={formatTokenCount(displayTotals?.input)} />
            <Metric label="输出" value={formatTokenCount(displayTotals?.output)} />
            <Metric
              label="缓存命中率"
              value={formatHitRate(displayTotals?.cacheHitRate)}
              hint={`读 ${formatTokenCount(displayTotals?.cacheRead)} / 写 ${formatTokenCount(displayTotals?.cacheWrite)}`}
            />
            <Metric label="未命中输入" value={formatTokenCount(displayTotals?.uncachedInput)} />
            <Metric
              label="记录数"
              value={(displayTotals?.records ?? 0).toLocaleString('en-US')}
            />
            <Metric label="模型数" value={`${overview.data.models.length}`} />
            <Metric label="项目数" value={`${overview.data.projects.length}`} />
          </div>

          {(displayTotals?.total ?? 0) === 0 ? (
            filteredTotals ? (
              <div
                data-testid="token-filter-empty"
                className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-12 text-center text-xs text-slate-500 dark:border-slate-700 dark:bg-slate-900/40 dark:text-slate-400"
              >
                当前筛选在该窗口内没有用量；清除筛选或换一个来源/模型。
              </div>
            ) : (
              <div
                data-testid="token-empty"
                className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-12 text-center text-xs text-slate-500 dark:border-slate-700 dark:bg-slate-900/40 dark:text-slate-400"
              >
                还没有本机会话用量：点“重新扫描”让后端读一次本地数据。
              </div>
            )
          ) : (
            <Suspense fallback={<Skeleton className="h-48 w-full rounded-2xl" />}>
              <section className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
                <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">每日趋势</h2>
                <div className="mt-3">
                  <TrendChart points={trendPoints} />
                </div>
              </section>
            </Suspense>
          )}

          <div className="grid gap-3 lg:grid-cols-2">
            <section className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
              <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">模型 Top</h2>
              <ul className="mt-2 space-y-1 text-xs">
                {modelRows.length === 0 ? (
                  <li className="text-slate-400 dark:text-slate-500">还没有模型数据</li>
                ) : (
                  modelRows.slice(0, 8).map((row) => (
                    <li
                      key={row.key}
                      data-testid={`token-model-${row.key}`}
                      className="flex items-center justify-between gap-2"
                    >
                      <span className="min-w-0 truncate font-mono text-[11px] text-slate-600 dark:text-slate-300">
                        {row.key}
                      </span>
                      <span className="shrink-0 tabular-nums text-slate-400 dark:text-slate-500">
                        {formatTokenCount(row.total)}
                      </span>
                    </li>
                  ))
                )}
              </ul>
            </section>

            <section className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
              <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">项目 Top</h2>
              <ul className="mt-2 space-y-1 text-xs">
                {projects.data?.projects.length ? (
                  projects.data.projects.slice(0, 8).map((row) => (
                    <li key={row.name} className="flex items-center justify-between gap-2">
                      <span className="min-w-0 truncate text-slate-600 dark:text-slate-300">{row.name}</span>
                      <span className="shrink-0 tabular-nums text-slate-400 dark:text-slate-500">
                        {formatTokenCount(row.total)} · {row.sessions} 会话
                      </span>
                    </li>
                  ))
                ) : (
                  <li className="text-slate-400 dark:text-slate-500">还没有项目数据</li>
                )}
              </ul>
            </section>
          </div>

          <section
            data-testid="token-sessions"
            className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-900"
          >
            <div className="border-b border-slate-200 px-4 py-2 text-xs font-medium text-slate-500 dark:border-slate-800 dark:text-slate-400">
              会话 Top（最近 {sessionRows.length} 条{sourceFilter ? '，已按来源筛选' : ''}）
            </div>
            <div className="max-h-72 overflow-auto scrollbar-thin">
              <table className="w-full min-w-[640px] text-xs">
                <thead className="sticky top-0 bg-slate-50/95 text-left text-[11px] text-slate-500 dark:bg-slate-900/95 dark:text-slate-400">
                  <tr>
                    <th className="px-3 py-2">会话</th>
                    <th className="px-3 py-2">来源</th>
                    <th className="px-3 py-2">项目</th>
                    <th className="px-3 py-2">Tokens</th>
                    <th className="px-3 py-2">最近使用</th>
                  </tr>
                </thead>
                <tbody>
                  {sessionRows.map((row) => (
                    <tr
                      key={`${row.source}:${row.sessionId}`}
                      data-testid={`token-session-${row.sessionId}`}
                      className="border-t border-slate-100 dark:border-slate-800"
                    >
                      <td className="max-w-[220px] truncate px-3 py-1.5 font-mono text-[11px] text-slate-600 dark:text-slate-300">
                        {row.sessionId}
                      </td>
                      <td className="px-3 py-1.5 text-slate-500 dark:text-slate-400">{tokenSourceLabel(row.source)}</td>
                      <td className="max-w-[160px] truncate px-3 py-1.5 text-slate-500 dark:text-slate-400">{row.project}</td>
                      <td className="px-3 py-1.5 tabular-nums text-slate-600 dark:text-slate-300">
                        {formatTokenCount(row.total)}
                      </td>
                      <td className="px-3 py-1.5 tabular-nums text-slate-400 dark:text-slate-500">
                        {row.lastUsedAt ? formatDateTime(row.lastUsedAt) : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : null}

      <p className="flex items-center gap-1.5 text-[11px] text-slate-400 dark:text-slate-500">
        <IconStats className="h-3.5 w-3.5" />
        数据只读自本机会话文件；不缓存 prompt/正文/完整路径。
      </p>
    </div>
  )
}

function formatBytesLabel(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`
  return `${bytes} B`
}
