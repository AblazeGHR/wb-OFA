import { useMemo, useRef, useState } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { describeError } from '../../lib/api'
import { cn } from '../../lib/cn'
import { useNow } from '../../lib/clock'
import { formatDateTime } from '../../lib/format'
import type { GatewayProtocol, RequestLogEntry } from '../../lib/types'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { Skeleton } from '../../app/ui/Skeleton'
import { IconAlert, IconLogs, IconRefresh } from '../../app/ui/icons'
import { useKeys, useLogs, type LogFilters } from '../../features/gateway/queries'
import {
  errorCodeLabel,
  formatMs,
  logTokens,
  protocolLabel,
  statusTone,
} from '../../features/gateway/presentation'

const LOG_GRID =
  'grid grid-cols-[120px_110px_130px_86px_70px_104px_116px_60px_108px_minmax(140px,1.2fr)] items-center gap-3 px-4'

const ROW_HEIGHT = 56
const VIRTUALIZE_THRESHOLD = 100

const COLUMNS = ['时间', '密钥', '模型', '协议', '状态', '延迟', 'Tokens 进/出', '积分', '来源 IP', '错误码'] as const

const INPUT_CLASSES =
  'h-9 rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-700 ' +
  'focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200'

interface FilterDraft {
  keyId: string
  model: string
  status: string
  protocol: '' | GatewayProtocol
}

const EMPTY_FILTERS: FilterDraft = { keyId: '', model: '', status: '', protocol: '' }

function Row({ log }: { log: RequestLogEntry }) {
  const error = log.errorCode
  return (
    <div
      role="row"
      data-testid={`log-row-${log.id}`}
      className={cn(LOG_GRID, 'h-14 border-t border-slate-100 text-sm dark:border-slate-800')}
    >
      <div role="cell" className="truncate tabular-nums text-slate-500 dark:text-slate-400">
        {formatDateTime(log.ts)}
      </div>
      <div role="cell" className="min-w-0">
        {log.keyName ? (
          <div className="min-w-0">
            <div className="truncate text-xs text-slate-700 dark:text-slate-200">{log.keyName}</div>
            <div className="truncate font-mono text-[11px] text-slate-400 dark:text-slate-500">
              {log.keyPrefix}…
            </div>
          </div>
        ) : (
          <span className="text-xs text-slate-400 dark:text-slate-500">未归属</span>
        )}
      </div>
      <div role="cell" className="truncate font-mono text-xs text-slate-600 dark:text-slate-300" title={log.model}>
        {log.model || '—'}
      </div>
      <div role="cell" className="truncate text-xs text-slate-500 dark:text-slate-400">
        {protocolLabel(log.protocol)}
      </div>
      <div role="cell">
        <Badge tone={statusTone(log.statusCode)}>{log.statusCode ?? '—'}</Badge>
      </div>
      <div role="cell" className="truncate text-xs tabular-nums text-slate-500 dark:text-slate-400">
        {formatMs(log.firstTokenMs)} / {formatMs(log.totalMs)}
      </div>
      <div role="cell" className="truncate text-xs tabular-nums text-slate-500 dark:text-slate-400">
        {logTokens(log)}
      </div>
      <div role="cell" className="truncate text-xs tabular-nums text-slate-500 dark:text-slate-400">
        {log.credit ?? '—'}
      </div>
      <div role="cell" className="truncate font-mono text-[11px] text-slate-500 dark:text-slate-400">
        {log.clientIp ?? '—'}
      </div>
      <div role="cell" className="min-w-0">
        {error ? (
          <span
            title={error}
            data-testid={`log-error-${log.id}`}
            className="block truncate text-xs text-rose-600 dark:text-rose-400"
          >
            {errorCodeLabel(error)}
          </span>
        ) : (
          <span className="text-xs text-slate-300 dark:text-slate-600">—</span>
        )}
      </div>
    </div>
  )
}

/** 网关请求日志：只看元数据；keyset 分页 + 筛选 + 超过 100 行虚拟化。 */
export default function LogsPage() {
  const [draft, setDraft] = useState<FilterDraft>(EMPTY_FILTERS)
  const [filters, setFilters] = useState<LogFilters>({})
  const parentRef = useRef<HTMLDivElement>(null)
  const now = useNow()

  const keysQuery = useKeys()
  const query = useLogs(filters)
  const logs = useMemo(
    () => (query.data?.pages ?? []).flatMap((page) => page.logs),
    [query.data],
  )
  const virtualize = logs.length > VIRTUALIZE_THRESHOLD
  const virtualizer = useVirtualizer({
    count: virtualize ? logs.length : 0,
    getScrollElement: () => parentRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 10,
  })

  const apply = () => {
    setFilters({
      keyId: draft.keyId || undefined,
      model: draft.model.trim() || undefined,
      status: draft.status.trim() || undefined,
      protocol: draft.protocol || undefined,
    })
  }

  const clear = () => {
    setDraft(EMPTY_FILTERS)
    setFilters({})
  }

  const hasFilters = Boolean(filters.keyId || filters.model || filters.status || filters.protocol)
  const empty = !query.isPending && !query.isError && logs.length === 0

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">请求日志</h1>
            {logs.length > 0 ? <Badge tone="neutral">{logs.length}</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            只有元数据，不含请求/响应正文；按 id 倒序 keyset 分页 · {new Date(now).toLocaleTimeString('zh-CN')}
          </p>
        </div>
        <Button
          variant="secondary"
          loading={query.isFetching && !query.isFetchingNextPage}
          onClick={() => void query.refetch()}
          data-testid="logs-refresh"
        >
          <IconRefresh />
          刷新
        </Button>
      </div>

      <div className="flex flex-wrap items-end gap-2">
        <label className="text-xs text-slate-500 dark:text-slate-400">
          密钥
          <select
            value={draft.keyId}
            onChange={(event) => setDraft((previous) => ({ ...previous, keyId: event.target.value }))}
            aria-label="按密钥筛选"
            data-testid="logs-key-filter"
            className={`mt-1 block ${INPUT_CLASSES}`}
          >
            <option value="">全部密钥</option>
            {(keysQuery.data?.keys ?? []).map((key) => (
              <option key={key.id} value={key.id}>
                {key.name || key.prefix}
              </option>
            ))}
          </select>
        </label>

        <label className="text-xs text-slate-500 dark:text-slate-400">
          模型
          <input
            value={draft.model}
            onChange={(event) => setDraft((previous) => ({ ...previous, model: event.target.value }))}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault()
                apply()
              }
            }}
            placeholder="精确匹配，如 hunyuan-large"
            aria-label="按模型筛选"
            data-testid="logs-model-filter"
            className={`mt-1 block w-56 ${INPUT_CLASSES}`}
          />
        </label>

        <label className="text-xs text-slate-500 dark:text-slate-400">
          状态
          <input
            value={draft.status}
            onChange={(event) => setDraft((previous) => ({ ...previous, status: event.target.value }))}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault()
                apply()
              }
            }}
            placeholder="200 / 4xx"
            aria-label="按状态筛选"
            data-testid="logs-status-filter"
            className={`mt-1 block w-28 ${INPUT_CLASSES}`}
          />
        </label>

        <label className="text-xs text-slate-500 dark:text-slate-400">
          协议
          <select
            value={draft.protocol}
            onChange={(event) =>
              setDraft((previous) => ({ ...previous, protocol: event.target.value as FilterDraft['protocol'] }))
            }
            aria-label="按协议筛选"
            data-testid="logs-protocol-filter"
            className={`mt-1 block ${INPUT_CLASSES}`}
          >
            <option value="">全部协议</option>
            <option value="chat">Chat</option>
            <option value="responses">Responses</option>
            <option value="messages">Messages</option>
          </select>
        </label>

        <Button variant="primary" onClick={apply} data-testid="logs-apply">
          应用筛选
        </Button>
        {hasFilters ? (
          <Button variant="ghost" onClick={clear} data-testid="logs-clear">
            清除
          </Button>
        ) : null}
      </div>

      {query.isError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <span className="flex items-center gap-2">
            <IconAlert className="h-4 w-4 shrink-0" />
            无法加载日志：{describeError(query.error)}
          </span>
          <Button size="sm" variant="secondary" onClick={() => void query.refetch()}>
            重试
          </Button>
        </div>
      ) : null}

      {query.isPending ? (
        <div className="space-y-2" aria-busy="true" aria-label="正在加载日志">
          <Skeleton className="h-10 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
        </div>
      ) : null}

      {empty ? (
        <div
          data-testid="logs-empty"
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-16 text-center dark:border-slate-700 dark:bg-slate-900/40"
        >
          <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500">
            <IconLogs className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-sm font-semibold text-slate-900 dark:text-slate-100">
            {hasFilters ? '当前筛选没有匹配日志' : '还没有请求日志'}
          </h2>
          <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            {hasFilters ? '试试放宽筛选条件或清除筛选。' : '通过 /v1/* 发起请求后，这里会出现元数据。'}
          </p>
        </div>
      ) : null}

      {logs.length > 0 ? (
        <>
          <div
            role="table"
            aria-label="请求日志"
            className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-900"
          >
            <div ref={parentRef} className="max-h-[calc(100vh-22rem)] overflow-auto scrollbar-thin">
              <div className="min-w-[1150px]">
                <div
                  role="row"
                  className={cn(
                    LOG_GRID,
                    'sticky top-0 z-10 h-10 border-b border-slate-200 bg-slate-50/95 text-xs font-medium text-slate-500 backdrop-blur dark:border-slate-800 dark:bg-slate-900/95 dark:text-slate-400',
                  )}
                >
                  {COLUMNS.map((column) => (
                    <div key={column} role="columnheader" className="truncate">
                      {column}
                    </div>
                  ))}
                </div>

                {virtualize ? (
                  <div style={{ height: virtualizer.getTotalSize() }} className="relative">
                    {virtualizer.getVirtualItems().map((item) => {
                      const log = logs[item.index]
                      return (
                        <div
                          key={log.id}
                          className="absolute inset-x-0 top-0"
                          style={{ height: item.size, transform: `translateY(${item.start}px)` }}
                        >
                          <Row log={log} />
                        </div>
                      )
                    })}
                  </div>
                ) : (
                  logs.map((log) => <Row key={log.id} log={log} />)
                )}
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-slate-400 dark:text-slate-500">已加载 {logs.length} 条</span>
            {query.hasNextPage ? (
              <Button
                size="sm"
                variant="secondary"
                loading={query.isFetchingNextPage}
                onClick={() => void query.fetchNextPage()}
                data-testid="logs-load-more"
              >
                加载更早的日志
              </Button>
            ) : (
              <span className="text-xs text-slate-400 dark:text-slate-500">没有更早的日志</span>
            )}
          </div>
        </>
      ) : null}
    </div>
  )
}
