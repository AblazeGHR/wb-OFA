import { useRef } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { cn } from '../../lib/cn'
import { formatBytes, formatEpochRelative } from '../../lib/format'
import type { SessionSummary } from '../../lib/types'
import type { SessionCopyFilterStatus } from './presentation'
import { SESSION_COPY_FILTER_LABEL } from './presentation'

export const SESSION_GRID =
  'grid grid-cols-[28px_minmax(160px,2fr)_124px_68px_84px_120px] items-center gap-3 px-4'

const ROW_HEIGHT = 56
/** 与账号表/日志表同口径：>100 行启用虚拟滚动。 */
const VIRTUALIZE_THRESHOLD = 100

const COLUMNS = ['', '标题', '更新时间', '消息', '大小', '工作区'] as const

export interface SessionTableProps {
  sessions: SessionSummary[]
  selected: Set<string>
  nowMs: number
  /** sourceSessionId → 复制状态（来自会话关联组）。 */
  copyStatuses?: Map<string, SessionCopyFilterStatus>
  onToggle: (id: string) => void
  onToggleAll: () => void
  onOpen: (session: SessionSummary) => void
}

function Row({
  session,
  checked,
  nowMs,
  copyStatus,
  onToggle,
  onOpen,
}: {
  session: SessionSummary
  checked: boolean
  nowMs: number
  copyStatus?: SessionCopyFilterStatus
  onToggle: (id: string) => void
  onOpen: (session: SessionSummary) => void
}) {
  return (
    <div
      role="row"
      data-testid={`session-row-${session.id}`}
      className={cn(
        SESSION_GRID,
        'h-14 border-t border-slate-100 text-sm dark:border-slate-800',
        checked && 'bg-indigo-50/50 dark:bg-indigo-500/5',
      )}
    >
      <div role="cell" className="flex items-center">
        <input
          type="checkbox"
          checked={checked}
          onChange={() => onToggle(session.id)}
          aria-label={`选择会话 ${session.title}`}
          data-testid={`session-check-${session.id}`}
          className="h-4 w-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500 dark:border-slate-600 dark:bg-slate-900"
        />
      </div>
      <div role="cell" className="min-w-0">
        <div className="flex min-w-0 items-center gap-1.5">
          <button
            type="button"
            onClick={() => onOpen(session)}
            className="min-w-0 flex-1 truncate text-left text-slate-800 hover:text-indigo-600 hover:underline dark:text-slate-100 dark:hover:text-indigo-300"
            title={session.title}
            data-testid={`session-open-${session.id}`}
          >
            {session.title || session.id}
          </button>
          {copyStatus ? (
            <span
              data-testid={`session-copy-${session.id}`}
              className={cn(
                'shrink-0 rounded px-1 py-0.5 text-[10px] font-medium ring-1 ring-inset',
                copyStatus === 'copied'
                  ? 'bg-emerald-50 text-emerald-700 ring-emerald-200 dark:bg-emerald-500/10 dark:text-emerald-300 dark:ring-emerald-500/30'
                  : copyStatus === 'conflict'
                    ? 'bg-amber-50 text-amber-700 ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30'
                    : 'bg-rose-50 text-rose-700 ring-rose-200 dark:bg-rose-500/10 dark:text-rose-300 dark:ring-rose-500/30',
              )}
              title={SESSION_COPY_FILTER_LABEL[copyStatus]}
            >
              {SESSION_COPY_FILTER_LABEL[copyStatus]}
            </span>
          ) : null}
        </div>
        <div className="truncate font-mono text-[11px] text-slate-400 dark:text-slate-500">
          {session.id}
        </div>
      </div>
      <div role="cell" className="truncate tabular-nums text-slate-500 dark:text-slate-400">
        {formatEpochRelative(session.updatedAt, nowMs)}
      </div>
      <div role="cell" className="tabular-nums text-slate-500 dark:text-slate-400">
        {session.messageCount}
      </div>
      <div role="cell" className="tabular-nums text-slate-500 dark:text-slate-400">
        {formatBytes(session.bytes)}
      </div>
      <div role="cell" className="truncate text-slate-500 dark:text-slate-400">
        {session.workspace ?? '—'}
      </div>
    </div>
  )
}

/** 会话列表；>100 行自动虚拟化。 */
export function SessionTable({
  sessions,
  selected,
  nowMs,
  copyStatuses,
  onToggle,
  onToggleAll,
  onOpen,
}: SessionTableProps) {
  const parentRef = useRef<HTMLDivElement>(null)
  const virtualize = sessions.length > VIRTUALIZE_THRESHOLD
  const allSelected = sessions.length > 0 && sessions.every((session) => selected.has(session.id))

  const virtualizer = useVirtualizer({
    count: virtualize ? sessions.length : 0,
    getScrollElement: () => parentRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 10,
  })

  return (
    <div
      role="table"
      aria-rowcount={sessions.length}
      aria-label="会话列表"
      className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-900"
    >
      <div
        ref={parentRef}
        className="max-h-[calc(100vh-19rem)] overflow-auto scrollbar-thin"
        data-testid="session-table-scroll"
      >
        <div className="min-w-[760px]">
          <div
            role="row"
            className={cn(
              SESSION_GRID,
              'sticky top-0 z-10 h-10 border-b border-slate-200 bg-slate-50/95 text-xs font-medium text-slate-500 backdrop-blur dark:border-slate-800 dark:bg-slate-900/95 dark:text-slate-400',
            )}
          >
            <div role="columnheader" className="flex items-center">
              <input
                type="checkbox"
                checked={allSelected}
                onChange={onToggleAll}
                aria-label="全选会话"
                data-testid="session-select-all"
                className="h-4 w-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500 dark:border-slate-600 dark:bg-slate-900"
              />
            </div>
            {COLUMNS.slice(1).map((column) => (
              <div key={column} role="columnheader" className="truncate">
                {column}
              </div>
            ))}
          </div>

          {virtualize ? (
            <div style={{ height: virtualizer.getTotalSize() }} className="relative">
              {virtualizer.getVirtualItems().map((virtualItem) => {
                const session = sessions[virtualItem.index]
                return (
                  <div
                    key={session.id}
                    className="absolute inset-x-0 top-0"
                    style={{
                      height: virtualItem.size,
                      transform: `translateY(${virtualItem.start}px)`,
                    }}
                  >
                    <Row
                      session={session}
                      checked={selected.has(session.id)}
                      nowMs={nowMs}
                      onToggle={onToggle}
                      onOpen={onOpen}
                    />
                  </div>
                )
              })}
            </div>
          ) : (
            sessions.map((session) => (
              <Row
                key={session.id}
                session={session}
                checked={selected.has(session.id)}
                nowMs={nowMs}
                copyStatus={copyStatuses?.get(session.id)}
                onToggle={onToggle}
                onOpen={onOpen}
              />
            ))
          )}
        </div>
      </div>
    </div>
  )
}
