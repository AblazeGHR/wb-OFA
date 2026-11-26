import { useEffect, useMemo, useState } from 'react'
import { describeError } from '../../lib/api'
import { useNow } from '../../lib/clock'
import type { SessionSummary, SessionsClient } from '../../lib/types'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { Skeleton } from '../../app/ui/Skeleton'
import { IconAlert, IconChat, IconCopy, IconRefresh } from '../../app/ui/icons'
import { ApiErrorBanner } from '../../features/system/ApiErrorBanner'
import { useAccounts } from '../../features/accounts/queries'
import { isSidecarUnavailable } from '../../features/clients/presentation'
import {
  SESSION_CLIENT_LABEL,
  SESSION_CLIENTS,
  SESSION_COPY_FILTER_LABEL,
  deriveSessionCopyStatuses,
  type SessionCopyFilterStatus,
} from '../../features/sessions/presentation'
import { useSessions } from '../../features/sessions/queries'
import { useSessionLinks } from '../../features/links/queries'
import { SessionTable } from '../../features/sessions/SessionTable'
import { SessionDetailPanel } from '../../features/sessions/SessionDetailPanel'
import { CopySessionsDialog } from '../../features/sessions/CopySessionsDialog'

const SELECT_CLASSES =
  'h-9 rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-700 ' +
  'focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200'

/** 会话页：选客户端 + 账号列会话，详情抽屉与复制流程。 */
export default function SessionsPage() {
  const { data: accountsData } = useAccounts()
  const accounts = accountsData?.accounts ?? []
  const now = useNow()

  const [client, setClient] = useState<SessionsClient>('workbuddy')
  const [accountId, setAccountId] = useState('')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [detailId, setDetailId] = useState<string | null>(null)
  const [copyIds, setCopyIds] = useState<string[] | null>(null)
  const [statusFilter, setStatusFilter] = useState<'all' | SessionCopyFilterStatus>('all')
  const [sortOrder, setSortOrder] = useState<'recent' | 'oldest'>('recent')

  // 默认选第一个账号（账号列表异步到达）
  useEffect(() => {
    if (!accountId && accounts.length > 0) setAccountId(accounts[0].id)
  }, [accounts, accountId])

  // 切换筛选/排序后清空选择与详情
  useEffect(() => {
    setSelected(new Set())
    setDetailId(null)
  }, [client, accountId, statusFilter, sortOrder])

  const query = useSessions({ client, accountId })
  const sessions = query.data?.sessions ?? []
  const linksQuery = useSessionLinks(client)
  const copyStatuses = useMemo(
    () => deriveSessionCopyStatuses(linksQuery.data?.links ?? []),
    [linksQuery.data],
  )
  const visibleSessions = useMemo(() => {
    const filtered =
      statusFilter === 'all'
        ? sessions
        : sessions.filter((session) => copyStatuses.get(session.id) === statusFilter)
    return [...filtered].sort((left, right) =>
      sortOrder === 'recent' ? right.updatedAt - left.updatedAt : left.updatedAt - right.updatedAt,
    )
  }, [sessions, statusFilter, sortOrder, copyStatuses])
  const titles = useMemo(() => {
    const map = new Map<string, string>()
    for (const session of sessions) map.set(session.id, session.title)
    return map
  }, [sessions])

  const sidecarDown = query.isError && isSidecarUnavailable(query.error)
  const otherError = query.isError && !isSidecarUnavailable(query.error)
  const selectedIds = [...selected]

  const toggle = (id: string) => {
    setSelected((previous) => {
      const next = new Set(previous)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const toggleAll = () => {
    setSelected((previous) =>
      previous.size === visibleSessions.length
        ? new Set()
        : new Set(visibleSessions.map((session) => session.id)),
    )
  }

  const openCopy = (ids: string[]) => {
    if (ids.length === 0) return
    setCopyIds(ids)
  }

  const empty = !query.isPending && !query.isError && sessions.length === 0
  const filteredEmpty =
    !query.isPending && !query.isError && sessions.length > 0 && visibleSessions.length === 0

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">会话</h1>
            {visibleSessions.length > 0 ? (
              <Badge tone="neutral">{visibleSessions.length}</Badge>
            ) : null}
            {typeof query.data?.skipped === 'number' && query.data.skipped > 0 ? (
              <Badge tone="warning">跳过 {query.data.skipped} 个损坏索引</Badge>
            ) : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            通过 sidecar 读取客户端数据目录；复制只在你确认后执行。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            loading={query.isFetching && !query.isPending}
            onClick={() => void query.refetch()}
            disabled={!accountId}
            data-testid="sessions-refresh"
          >
            <IconRefresh />
            刷新
          </Button>
          <Button
            variant="primary"
            onClick={() => openCopy(selectedIds)}
            disabled={selectedIds.length === 0 || sidecarDown}
            data-testid="sessions-copy-selected"
          >
            <IconCopy />
            复制选中（{selectedIds.length}）
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
          客户端
          <select
            value={client}
            onChange={(event) => setClient(event.target.value as SessionsClient)}
            aria-label="选择客户端"
            data-testid="sessions-client"
            className={SELECT_CLASSES}
          >
            {SESSION_CLIENTS.map((option) => (
              <option key={option} value={option}>
                {SESSION_CLIENT_LABEL[option]}
              </option>
            ))}
          </select>
        </label>

        <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
          账号
          <select
            value={accountId}
            onChange={(event) => setAccountId(event.target.value)}
            aria-label="选择账号"
            data-testid="sessions-account"
            className={SELECT_CLASSES}
          >
            {accounts.length === 0 ? <option value="">没有账号</option> : null}
            {accounts.map((account) => (
              <option key={account.id} value={account.id}>
                {account.nickname || account.id}
              </option>
            ))}
          </select>
        </label>

        <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
          状态
          <select
            value={statusFilter}
            onChange={(event) =>
              setStatusFilter(event.target.value as 'all' | SessionCopyFilterStatus)
            }
            aria-label="筛选复制状态"
            data-testid="sessions-status"
            className={SELECT_CLASSES}
          >
            <option value="all">全部状态</option>
            {(['copied', 'conflict', 'failed'] as const).map((status) => (
              <option key={status} value={status}>
                {SESSION_COPY_FILTER_LABEL[status]}
              </option>
            ))}
          </select>
        </label>

        <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
          排序
          <select
            value={sortOrder}
            onChange={(event) => setSortOrder(event.target.value as 'recent' | 'oldest')}
            aria-label="会话排序"
            data-testid="sessions-sort"
            className={SELECT_CLASSES}
          >
            <option value="recent">最近优先</option>
            <option value="oldest">最早优先</option>
          </select>
        </label>

        {selectedIds.length > 0 ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setSelected(new Set())}
            data-testid="sessions-clear-selection"
          >
            清空选择（{selectedIds.length}）
          </Button>
        ) : null}
      </div>

      {sidecarDown ? (
        <div
          role="alert"
          data-testid="sessions-sidecar-down"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
        >
          <span className="flex items-start gap-2">
            <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <span>sidecar 未运行：无法读取或复制会话。确认 sidecar 已启动后重试。</span>
          </span>
          <Button size="sm" variant="secondary" onClick={() => void query.refetch()} data-testid="sessions-retry">
            重试
          </Button>
        </div>
      ) : null}

      {otherError ? (
        <ApiErrorBanner
          error={query.error}
          title={<>无法读取会话：{describeError(query.error)}</>}
          onRetry={() => void query.refetch()}
          testId="sessions-error"
        />
      ) : null}

      {query.isPending && accountId ? (
        <div className="space-y-2" aria-busy="true" aria-label="正在读取会话">
          <Skeleton className="h-10 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
        </div>
      ) : null}

      {accounts.length === 0 ? (
        <div
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-16 text-center dark:border-slate-700 dark:bg-slate-900/40"
          data-testid="sessions-no-accounts"
        >
          <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500">
            <IconChat className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-sm font-semibold text-slate-900 dark:text-slate-100">还没有账号</h2>
          <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            会话按账号隔离，先到「账号」页扫码登录一个账号。
          </p>
        </div>
      ) : null}

      {empty && accounts.length > 0 ? (
        <div
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-16 text-center dark:border-slate-700 dark:bg-slate-900/40"
          data-testid="sessions-empty"
        >
          <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500">
            <IconChat className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-sm font-semibold text-slate-900 dark:text-slate-100">
            该账号在此客户端没有会话
          </h2>
          <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            换一个客户端或账号看看；也可能是客户端还没产生会话数据。
          </p>
        </div>
      ) : null}

      {filteredEmpty ? (
        <div
          data-testid="sessions-filter-empty"
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-12 text-center text-xs text-slate-500 dark:border-slate-700 dark:bg-slate-900/40 dark:text-slate-400"
        >
          没有符合当前状态筛选的会话；可切回“全部状态”或到「关联会话」页处理冲突。
        </div>
      ) : null}

      {visibleSessions.length > 0 ? (
        <>
          <SessionTable
            sessions={visibleSessions}
            copyStatuses={copyStatuses}
            selected={selected}
            nowMs={now}
            onToggle={toggle}
            onToggleAll={toggleAll}
            onOpen={(session: SessionSummary) => setDetailId(session.id)}
          />
          <p className="text-xs text-slate-400 dark:text-slate-500">
            已选 {selectedIds.length} / {visibleSessions.length} 个会话
            {statusFilter === 'all' ? '' : '（已筛选）'}
            {typeof query.data?.skipped === 'number' && query.data.skipped > 0
              ? ` · 另有 ${query.data.skipped} 个损坏索引被跳过`
              : ''}
          </p>
        </>
      ) : null}

      <SessionDetailPanel
        open={detailId !== null}
        onClose={() => setDetailId(null)}
        client={client}
        accountId={accountId}
        sessionId={detailId}
        nowMs={now}
        onCopy={(session) => {
          setDetailId(null)
          openCopy([session.id])
        }}
      />

      <CopySessionsDialog
        open={copyIds !== null}
        onClose={() => setCopyIds(null)}
        client={client}
        fromAccountId={accountId}
        sessionIds={copyIds ?? []}
        titles={titles}
      />
    </div>
  )
}
