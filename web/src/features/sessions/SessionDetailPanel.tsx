import { useEffect } from 'react'
import { createPortal } from 'react-dom'
import { describeError } from '../../lib/api'
import { formatBytes, formatEpochRelative } from '../../lib/format'
import type { SessionSummary, SessionsClient } from '../../lib/types'
import { Button } from '../../app/ui/Button'
import { Skeleton } from '../../app/ui/Skeleton'
import { IconAlert, IconClose, IconCopy } from '../../app/ui/icons'
import { useSessionDetail } from './queries'

export interface SessionDetailPanelProps {
  open: boolean
  onClose: () => void
  client: SessionsClient
  accountId: string
  sessionId: string | null
  nowMs: number
  onCopy: (session: SessionSummary) => void
}

/** 会话详情抽屉：标题、消息数、首条用户消息摘要。 */
export function SessionDetailPanel({
  open,
  onClose,
  client,
  accountId,
  sessionId,
  nowMs,
  onCopy,
}: SessionDetailPanelProps) {
  const query = useSessionDetail({ client, accountId, sessionId })

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open, onClose])

  if (!open) return null
  const detail = query.data ?? null

  return createPortal(
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-slate-950/40 backdrop-blur-[1px]" onClick={onClose} aria-hidden="true" />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="会话详情"
        data-testid="session-detail"
        className="relative flex h-full w-full max-w-md flex-col border-l border-slate-200 bg-white shadow-2xl dark:border-slate-800 dark:bg-slate-900"
      >
        <header className="flex items-start justify-between gap-3 border-b border-slate-100 px-5 py-4 dark:border-slate-800">
          <div className="min-w-0">
            <h2 className="truncate text-base font-semibold text-slate-900 dark:text-slate-100">
              {detail?.title || '会话详情'}
            </h2>
            <p className="mt-0.5 truncate font-mono text-[11px] text-slate-400 dark:text-slate-500">
              {sessionId}
            </p>
          </div>
          <Button variant="ghost" size="sm" aria-label="关闭详情" onClick={onClose} data-testid="session-detail-close">
            <IconClose />
          </Button>
        </header>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          {query.isPending ? (
            <div className="space-y-2" aria-busy="true">
              <Skeleton className="h-4 w-32" />
              <Skeleton className="h-20 w-full" />
            </div>
          ) : null}

          {query.isError ? (
            <p role="alert" className="flex items-center gap-2 text-sm text-rose-600 dark:text-rose-400">
              <IconAlert className="h-4 w-4" />
              {describeError(query.error)}
            </p>
          ) : null}

          {detail ? (
            <div className="space-y-4">
              <dl className="grid grid-cols-2 gap-3 text-xs">
                <div>
                  <dt className="text-slate-400 dark:text-slate-500">更新时间</dt>
                  <dd className="mt-0.5 tabular-nums text-slate-600 dark:text-slate-300">
                    {formatEpochRelative(detail.updatedAt, nowMs)}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-400 dark:text-slate-500">消息数</dt>
                  <dd className="mt-0.5 tabular-nums text-slate-600 dark:text-slate-300">
                    {detail.messageCount}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-400 dark:text-slate-500">大小</dt>
                  <dd className="mt-0.5 tabular-nums text-slate-600 dark:text-slate-300">
                    {formatBytes(detail.bytes)}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-400 dark:text-slate-500">工作区</dt>
                  <dd className="mt-0.5 truncate text-slate-600 dark:text-slate-300">
                    {detail.workspace ?? '—'}
                  </dd>
                </div>
              </dl>

              <section>
                <h3 className="text-xs font-medium text-slate-500 dark:text-slate-400">
                  首条用户消息摘要
                </h3>
                <p
                  data-testid="session-first-message"
                  className="mt-1 whitespace-pre-wrap break-words rounded-lg bg-slate-50 px-3 py-2 text-xs leading-relaxed text-slate-700 dark:bg-slate-800/60 dark:text-slate-200"
                >
                  {detail.firstUserMessage || '（该会话没有用户消息）'}
                </p>
              </section>
            </div>
          ) : null}
        </div>

        <footer className="flex items-center justify-end gap-2 border-t border-slate-100 px-5 py-3 dark:border-slate-800">
          <Button variant="secondary" onClick={onClose}>
            关闭
          </Button>
          <Button
            variant="primary"
            disabled={!detail}
            onClick={() => detail && onCopy(detail)}
            data-testid="session-detail-copy"
          >
            <IconCopy />
            复制此会话
          </Button>
        </footer>
      </aside>
    </div>,
    document.body,
  )
}
