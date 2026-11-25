import { useRef } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { cn } from '../../lib/cn'
import { formatDateTime } from '../../lib/format'
import type { CheckinLog } from '../../lib/types'
import { Badge } from '../../app/ui/Badge'
import {
  CHECKIN_KIND_LABEL,
  CHECKIN_STATUS_LABEL,
  checkinStatusTone,
} from './presentation'

export const LOG_GRID =
  'grid grid-cols-[132px_minmax(120px,1.1fr)_84px_84px_minmax(180px,2fr)] items-center gap-3 px-4'

const ROW_HEIGHT = 56
/** 与账号表同口径：超过 100 行启用虚拟滚动（ARCHITECTURE §5）。 */
const VIRTUALIZE_THRESHOLD = 100

const COLUMNS = ['时间', '账号', '类型', '状态', '说明'] as const

interface RowProps {
  log: CheckinLog
  accountName: (accountId: string) => string
}

function LogRow({ log, accountName }: RowProps) {
  const name = accountName(log.accountId)

  return (
    <div
      role="row"
      data-testid={`log-row-${log.id}`}
      className={cn(
        LOG_GRID,
        'h-14 border-t border-slate-100 text-sm dark:border-slate-800',
      )}
    >
      <div role="cell" className="truncate tabular-nums text-slate-500 dark:text-slate-400">
        {formatDateTime(log.createdAt)}
      </div>
      <div role="cell" className="min-w-0">
        <div className="truncate text-slate-700 dark:text-slate-200" title={log.accountId}>
          {name}
        </div>
      </div>
      <div role="cell">
        <Badge tone="neutral">{CHECKIN_KIND_LABEL[log.kind] ?? log.kind}</Badge>
      </div>
      <div role="cell">
        <Badge tone={checkinStatusTone(log.status)}>
          {CHECKIN_STATUS_LABEL[log.status] ?? log.status}
        </Badge>
      </div>
      <div
        role="cell"
        title={log.message}
        className="truncate text-slate-500 dark:text-slate-400"
      >
        {log.message || '—'}
      </div>
    </div>
  )
}

function TableHeader() {
  return (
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
  )
}

export interface LogTableProps {
  logs: CheckinLog[]
  accountName: (accountId: string) => string
}

/** 任务日志表；行数超过 100 时自动切到 @tanstack/react-virtual。 */
export function LogTable({ logs, accountName }: LogTableProps) {
  const parentRef = useRef<HTMLDivElement>(null)
  const virtualize = logs.length > VIRTUALIZE_THRESHOLD

  const virtualizer = useVirtualizer({
    count: virtualize ? logs.length : 0,
    getScrollElement: () => parentRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 10,
  })

  return (
    <div
      role="table"
      aria-rowcount={logs.length}
      aria-label="任务记录"
      className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-900"
    >
      <div
        ref={parentRef}
        className="max-h-[calc(100vh-20rem)] overflow-auto scrollbar-thin"
        data-testid="log-table-scroll"
      >
        <div className="min-w-[720px]">
          <TableHeader />

          {virtualize ? (
            <div style={{ height: virtualizer.getTotalSize() }} className="relative">
              {virtualizer.getVirtualItems().map((virtualItem) => {
                const log = logs[virtualItem.index]
                return (
                  <div
                    key={log.id}
                    className="absolute inset-x-0 top-0"
                    style={{
                      height: virtualItem.size,
                      transform: `translateY(${virtualItem.start}px)`,
                    }}
                  >
                    <LogRow log={log} accountName={accountName} />
                  </div>
                )
              })}
            </div>
          ) : (
            logs.map((log) => <LogRow key={log.id} log={log} accountName={accountName} />)
          )}
        </div>
      </div>
    </div>
  )
}
