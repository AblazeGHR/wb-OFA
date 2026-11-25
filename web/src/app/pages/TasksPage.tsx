import { useMemo, useState } from 'react'
import { describeError, isUnauthorized } from '../../lib/api'
import { usePageVisible } from '../../lib/usePageVisible'
import { useAccounts } from '../../features/accounts/queries'
import { DEFAULT_LOG_LIMIT, LOG_LIMIT_OPTIONS, useCheckinLogs } from '../../features/tasks/queries'
import { LogTable } from '../../features/tasks/LogTable'
import { Button } from '../ui/Button'
import { AdminTokenPrompt } from '../../features/system/AdminTokenPrompt'
import { Skeleton } from '../ui/Skeleton'
import { IconAlert, IconRefresh, IconTasks } from '../ui/icons'

const SELECT_CLASSES =
  'h-9 rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-700 ' +
  'focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200'

/** 任务记录：签到/活跃/保活日志，账号筛选 + 最近 N 条，30s 可见时自动刷新。 */
export default function TasksPage() {
  const [accountId, setAccountId] = useState('')
  const [limit, setLimit] = useState<number>(DEFAULT_LOG_LIMIT)
  const visible = usePageVisible()

  const filters = useMemo(
    () => ({ accountId: accountId || undefined, limit }),
    [accountId, limit],
  )

  const logsQuery = useCheckinLogs(filters)
  const { data: accountsData } = useAccounts()

  const accounts = accountsData?.accounts ?? []
  const logs = logsQuery.data?.logs ?? []

  const accountNames = useMemo(() => {
    const map = new Map<string, string>()
    for (const account of accounts) {
      map.set(account.id, account.nickname || account.uidMasked || account.id)
    }
    return map
  }, [accounts])

  const accountName = (id: string) => accountNames.get(id) ?? id

  const isInitialLoading = logsQuery.isPending
  const isEmpty = !logsQuery.isPending && !logsQuery.isError && logs.length === 0
  const isRefreshing = logsQuery.isFetching

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">任务记录</h1>
            {logs.length > 0 ? (
              <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                {logs.length}
              </span>
            ) : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            每 30 秒自动刷新{visible ? '' : '（页面不可见，已暂停）'} · 签到/保活/活跃执行结果
          </p>
        </div>

        <Button
          variant="secondary"
          loading={isRefreshing}
          onClick={() => void logsQuery.refetch()}
          data-testid="logs-refresh"
        >
          <IconRefresh />
          刷新
        </Button>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
          账号
          <select
            value={accountId}
            onChange={(event) => setAccountId(event.target.value)}
            aria-label="按账号筛选"
            data-testid="logs-account-filter"
            className={SELECT_CLASSES}
          >
            <option value="">全部账号</option>
            {accounts.map((account) => (
              <option key={account.id} value={account.id}>
                {account.nickname || account.uidMasked || account.id}
              </option>
            ))}
          </select>
        </label>

        <label className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
          最近
          <select
            value={limit}
            onChange={(event) => setLimit(Number(event.target.value))}
            aria-label="最近多少条"
            data-testid="logs-limit"
            className={SELECT_CLASSES}
          >
            {LOG_LIMIT_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {option} 条
              </option>
            ))}
          </select>
        </label>

        {accountId ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setAccountId('')}
            data-testid="logs-clear-filters"
          >
            清除筛选
          </Button>
        ) : null}
      </div>

      {logsQuery.isError ? (
        <div
          role="alert"
          className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2">
              <IconAlert className="h-4 w-4 shrink-0" />
              无法加载任务记录：{describeError(logsQuery.error)}
            </span>
            <Button size="sm" variant="secondary" onClick={() => void logsQuery.refetch()}>
              重试
            </Button>
          </div>
          {isUnauthorized(logsQuery.error) ? (
            <AdminTokenPrompt onRetried={() => void logsQuery.refetch()} />
          ) : null}
        </div>
      ) : null}

      {isInitialLoading ? (
        <div className="space-y-2" aria-busy="true" aria-label="正在载入任务记录">
          <Skeleton className="h-10 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
        </div>
      ) : null}

      {isEmpty ? (
        <div
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-16 text-center dark:border-slate-700 dark:bg-slate-900/40"
          data-testid="logs-empty"
        >
          <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500">
            <IconTasks className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-sm font-semibold text-slate-900 dark:text-slate-100">
            暂无任务记录
          </h2>
          <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            {accountId
              ? '该账号还没有记录，试试切换账号或清除筛选。'
              : '在账号页执行签到，或等调度触发后，这里会出现执行结果。'}
          </p>
        </div>
      ) : null}

      {logs.length > 0 ? (
        <>
          <LogTable logs={logs} accountName={accountName} />
          <p className="text-xs text-slate-400 dark:text-slate-500">
            显示最近 {logs.length} 条{visible ? '' : ' · 自动刷新已暂停'}
          </p>
        </>
      ) : null}
    </div>
  )
}
