import { useMemo, useState } from 'react'
import { describeError, isUnauthorized } from '../../lib/api'
import { useNow } from '../../lib/clock'
import { cn } from '../../lib/cn'
import { formatRelative } from '../../lib/format'
import type { ModelSort } from '../../features/models/presentation'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Skeleton } from '../ui/Skeleton'
import { IconAlert, IconCpu, IconRefresh } from '../ui/icons'
import {
  SORT_OPTIONS,
  capabilityLabel,
  collectCapabilities,
  filterAndSortModels,
  formatContext,
  formatMultiplier,
  formatObservedCredits,
  sourceLabel,
  sourceTone,
} from '../../features/models/presentation'
import { useModels, useRefreshModels } from '../../features/models/queries'
import { AdminTokenPrompt } from '../../features/system/AdminTokenPrompt'

const MODEL_GRID =
  'grid grid-cols-[minmax(180px,1.6fr)_92px_92px_minmax(150px,1.1fr)_96px_72px_100px] items-center gap-3 px-4'

const INPUT_CLASSES =
  'h-9 rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-700 ' +
  'focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200'

/** 模型中心：目录、能力/积分/上下文与来源；refresh=true 强制重新探测上游。 */
export default function ModelsPage() {
  const { data, isPending, isError, error, refetch, isFetching } = useModels()
  const refresh = useRefreshModels()
  const now = useNow()

  const [search, setSearch] = useState('')
  const [capability, setCapability] = useState('')
  const [sort, setSort] = useState<ModelSort>('default')

  const models = data?.models ?? []
  const capabilities = useMemo(() => collectCapabilities(models), [models])
  const visible = useMemo(
    () => filterAndSortModels(models, { search, capability, sort }),
    [models, search, capability, sort],
  )

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">模型中心</h1>
            {models.length > 0 ? <Badge tone="neutral">{models.length}</Badge> : null}
            {data ? (
              <Badge tone={sourceTone(data.source)} title="模型目录来源">
                <span data-testid="models-source">{sourceLabel(data.source)}</span>
              </Badge>
            ) : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            {data
              ? `数据获取于 ${formatRelative(data.fetchedAt, now)} · 上游不给倍率时展示“未提供”`
              : '模型目录与实测积分'}
          </p>
        </div>

        <Button
          variant="secondary"
          loading={refresh.isPending || (isFetching && !isPending)}
          onClick={() => refresh.mutate()}
          data-testid="models-refresh"
        >
          <IconRefresh />
          重新探测
        </Button>
      </div>

      <div className="flex flex-wrap items-end gap-2">
        <label className="text-xs text-slate-500 dark:text-slate-400">
          搜索
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="模型 id 或显示名"
            aria-label="搜索模型"
            data-testid="models-search"
            className={`mt-1 block w-56 ${INPUT_CLASSES}`}
          />
        </label>

        <label className="text-xs text-slate-500 dark:text-slate-400">
          能力
          <select
            value={capability}
            onChange={(event) => setCapability(event.target.value)}
            aria-label="按能力筛选"
            data-testid="models-capability"
            className={`mt-1 block ${INPUT_CLASSES}`}
          >
            <option value="">全部能力</option>
            {capabilities.map((item) => (
              <option key={item} value={item}>
                {capabilityLabel(item)}
              </option>
            ))}
          </select>
        </label>

        <label className="text-xs text-slate-500 dark:text-slate-400">
          排序
          <select
            value={sort}
            onChange={(event) => setSort(event.target.value as ModelSort)}
            aria-label="排序方式"
            data-testid="models-sort"
            className={`mt-1 block ${INPUT_CLASSES}`}
          >
            {SORT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>

        {search || capability || sort !== 'default' ? (
          <Button
            variant="ghost"
            onClick={() => {
              setSearch('')
              setCapability('')
              setSort('default')
            }}
            data-testid="models-clear"
          >
            清除筛选
          </Button>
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
              无法加载模型目录：{describeError(error)}
            </span>
            <Button size="sm" variant="secondary" onClick={() => void refetch()}>
              重试
            </Button>
          </div>
          {isUnauthorized(error) ? <AdminTokenPrompt onRetried={() => void refetch()} /> : null}
        </div>
      ) : null}

      {isPending ? (
        <div className="space-y-2" aria-busy="true" aria-label="正在加载模型">
          <Skeleton className="h-10 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
        </div>
      ) : null}

      {!isPending && !isError && models.length === 0 ? (
        <div
          data-testid="models-empty"
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-16 text-center dark:border-slate-700 dark:bg-slate-900/40"
        >
          <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500">
            <IconCpu className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-sm font-semibold text-slate-900 dark:text-slate-100">没有模型</h2>
          <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            点“重新探测”让后端向上游取一次目录；不可达时会回退静态清单。
          </p>
        </div>
      ) : null}

      {models.length > 0 ? (
        <div
          role="table"
          aria-label="模型列表"
          data-testid="models-table"
          className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-900"
        >
          <div className="overflow-x-auto scrollbar-thin">
            <div className="min-w-[960px]">
              <div
                role="row"
                className={cn(
                  MODEL_GRID,
                  'h-10 border-b border-slate-200 bg-slate-50/95 text-xs font-medium text-slate-500 dark:border-slate-800 dark:bg-slate-900/95 dark:text-slate-400',
                )}
              >
                {['模型', '上下文', '最大输出', '能力', '实测积分/次', '倍率', '来源'].map((column) => (
                  <div key={column} role="columnheader" className="truncate">
                    {column}
                  </div>
                ))}
              </div>

              {visible.map((model) => (
                <div
                  key={model.id}
                  role="row"
                  data-testid={`model-row-${model.id}`}
                  className={cn(MODEL_GRID, 'border-t border-slate-100 py-2.5 text-sm dark:border-slate-800')}
                >
                  <div role="cell" className="min-w-0">
                    <div className="truncate font-mono text-xs text-slate-800 dark:text-slate-100" title={model.id}>
                      {model.id}
                    </div>
                    <div className="truncate text-[11px] text-slate-400 dark:text-slate-500">
                      {model.displayName || '—'}
                    </div>
                  </div>
                  <div role="cell" className="truncate text-xs tabular-nums text-slate-600 dark:text-slate-300">
                    {formatContext(model.contextWindow)}
                  </div>
                  <div role="cell" className="truncate text-xs tabular-nums text-slate-600 dark:text-slate-300">
                    {formatContext(model.maxOutput)}
                  </div>
                  <div role="cell" className="flex flex-wrap gap-1">
                    {model.capabilities.length === 0 ? (
                      <span className="text-xs text-slate-400 dark:text-slate-500">未声明</span>
                    ) : (
                      model.capabilities.map((item) => (
                        <Badge key={item} tone="neutral">
                          {capabilityLabel(item)}
                        </Badge>
                      ))
                    )}
                  </div>
                  <div role="cell" className="truncate text-xs tabular-nums text-slate-600 dark:text-slate-300">
                    {formatObservedCredits(model.observedCreditsPerRequest)}
                  </div>
                  <div role="cell" className="truncate text-xs tabular-nums text-slate-500 dark:text-slate-400">
                    {formatMultiplier(model.multiplier)}
                  </div>
                  <div role="cell">
                    <Badge tone={sourceTone(model.source)}>{sourceLabel(model.source)}</Badge>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      ) : null}

      {models.length > 0 && visible.length === 0 ? (
        <p data-testid="models-filtered-empty" className="text-xs text-slate-400 dark:text-slate-500">
          当前筛选没有匹配模型，试试清除筛选。
        </p>
      ) : null}

      <p className="text-[11px] text-slate-400 dark:text-slate-500">
        “实测积分/次”来自本地 usage_daily；“倍率”上游没有真源，恒为“未提供”，不做推测。
      </p>
    </div>
  )
}
