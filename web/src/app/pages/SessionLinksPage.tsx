import { useState } from 'react'
import { describeError } from '../../lib/api'
import { formatDateTime, formatRelative } from '../../lib/format'
import { useNow } from '../../lib/clock'
import { cn } from '../../lib/cn'
import type { LinkSyncResponse, SessionLink } from '../../lib/types'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { Skeleton } from '../ui/Skeleton'
import { useToast } from '../ui/toast'
import { IconAlert, IconChat, IconLink, IconRefresh } from '../ui/icons'
import { ApiErrorBanner } from '../../features/system/ApiErrorBanner'
import { isSidecarUnavailable } from '../../features/clients/presentation'
import {
  useDeleteSessionLink,
  useSessionLinks,
  useSyncSessionLink,
} from '../../features/links/queries'

const CLIENT_LABEL: Record<string, string> = {
  workbuddy: 'WorkBuddy',
  ide: 'CodeBuddy IDE',
  vscode: 'VS Code 插件',
}

const COPY_STATUS_LABEL: Record<string, string> = {
  appended: '已追加',
  overwritten: '已覆盖',
  conflict: '冲突',
  pending: '待同步',
  error: '失败',
  synced: '已同步',
}

function copyTone(status: string): 'success' | 'warning' | 'danger' | 'neutral' | 'info' {
  if (status === 'appended' || status === 'synced' || status === 'overwritten') return 'success'
  if (status === 'conflict') return 'warning'
  if (status === 'error') return 'danger'
  return 'neutral'
}

/** 关联会话页：按客户端分组展示，逐副本/整组同步，冲突可覆盖重试。 */
export default function SessionLinksPage() {
  const [client, setClient] = useState('')
  const query = useSessionLinks(client)
  const sync = useSyncSessionLink()
  const remove = useDeleteSessionLink()
  const toast = useToast()
  const now = useNow()

  const [results, setResults] = useState<Record<string, LinkSyncResponse>>({})
  const [syncingLink, setSyncingLink] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<SessionLink | null>(null)

  const links = query.data?.links ?? []
  const sidecarDown = query.isError && isSidecarUnavailable(query.error)
  const otherError = query.isError && !isSidecarUnavailable(query.error)

  const runSync = (link: SessionLink, overwrite: boolean, targetAccountId?: string) => {
    setSyncingLink(link.id)
    sync.mutate(
      { id: link.id, payload: { overwrite, ...(targetAccountId ? { targetAccountId } : {}) } },
      {
        onSuccess: (response) => {
          setResults((previous) => ({ ...previous, [link.id]: response }))
          if (response.ok) toast.push(`「${link.title || link.sourceSessionId}」同步完成`, 'success')
          else toast.push('同步存在冲突，可覆盖后重试', 'error')
        },
        onError: (error) => toast.push(describeError(error), 'error'),
        onSettled: () => setSyncingLink(null),
      },
    )
  }

  const confirmDelete = () => {
    if (!deleteTarget) return
    remove.mutate(deleteTarget.id, {
      onSuccess: () => {
        toast.push('关联已删除（会话本身未删除）', 'success')
        setDeleteTarget(null)
      },
      onError: (error) => toast.push(describeError(error), 'error'),
    })
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">关联会话</h1>
            {links.length > 0 ? <Badge tone="neutral">{links.length}</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            由复制任务自动建组；同步只追加/覆盖目标账号的会话文件，不删源会话。
          </p>
        </div>

        <div className="flex items-center gap-2">
          <select
            value={client}
            onChange={(event) => setClient(event.target.value)}
            aria-label="按客户端筛选"
            data-testid="links-client"
            className="h-9 rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
          >
            <option value="">全部客户端</option>
            <option value="workbuddy">WorkBuddy</option>
            <option value="ide">CodeBuddy IDE</option>
            <option value="vscode">VS Code 插件</option>
          </select>
          <Button variant="secondary" loading={query.isFetching} onClick={() => void query.refetch()} data-testid="links-refresh">
            <IconRefresh />
            刷新
          </Button>
        </div>
      </div>

      {sidecarDown ? (
        <div
          role="alert"
          data-testid="links-sidecar-down"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
        >
          <span className="flex items-start gap-2">
            <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
            sidecar 未运行：无法同步会话。确认 sidecar 已启动后重试。
          </span>
          <Button size="sm" variant="secondary" onClick={() => void query.refetch()} data-testid="links-retry">
            重试
          </Button>
        </div>
      ) : null}

      {otherError ? (
        <ApiErrorBanner
          error={query.error}
          title={<>无法加载关联：{describeError(query.error)}</>}
          onRetry={() => void query.refetch()}
          testId="links-error"
        />
      ) : null}

      {query.isPending ? (
        <div className="space-y-2" aria-busy="true">
          <Skeleton className="h-32 w-full rounded-2xl" />
          <Skeleton className="h-32 w-full rounded-2xl" />
        </div>
      ) : null}

      {!query.isPending && !query.isError && links.length === 0 ? (
        <div
          data-testid="links-empty"
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-16 text-center dark:border-slate-700 dark:bg-slate-900/40"
        >
          <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500">
            <IconLink className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-sm font-semibold text-slate-900 dark:text-slate-100">还没有关联</h2>
          <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            在「会话」页复制会话时，若副本带有 linkSuggestion 会自动建组。
          </p>
        </div>
      ) : null}

      <div className="space-y-3">
        {links.map((link) => {
          const result = results[link.id]
          const conflicted = result?.results.some((item) => item.status === 'conflict') ?? false
          const busy = syncingLink === link.id
          return (
            <article
              key={link.id}
              data-testid={`link-card-${link.id}`}
              className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex min-w-0 items-center gap-2">
                    <IconChat className="h-4 w-4 shrink-0 text-slate-400" />
                    <h2 className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">
                      {link.title || link.sourceSessionId}
                    </h2>
                    <Badge tone="info">{CLIENT_LABEL[link.client] ?? link.client}</Badge>
                  </div>
                  <p className="mt-1 truncate font-mono text-[11px] text-slate-400 dark:text-slate-500">
                    {link.sourceAccountId} / {link.sourceSessionId}
                  </p>
                  <p className="mt-0.5 text-[11px] text-slate-400 dark:text-slate-500">
                    基线 {link.baselineHash ?? '—'} · 更新于 {formatRelative(link.updatedAt, now)}
                  </p>
                </div>

                <div className="flex items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={busy && !conflicted}
                    onClick={() => runSync(link, false)}
                    data-testid={`link-sync-${link.id}`}
                  >
                    <IconRefresh />
                    同步全部
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="text-rose-600 hover:text-rose-500 dark:text-rose-400"
                    onClick={() => setDeleteTarget(link)}
                    data-testid={`link-delete-${link.id}`}
                  >
                    删除
                  </Button>
                </div>
              </div>

              <div className="mt-3 overflow-x-auto">
                <table className="w-full min-w-[560px] text-xs">
                  <thead className="text-left text-[11px] text-slate-400 dark:text-slate-500">
                    <tr>
                      <th className="py-1 pr-2">目标账号</th>
                      <th className="py-1 pr-2">会话</th>
                      <th className="py-1 pr-2">状态</th>
                      <th className="py-1 pr-2">基线</th>
                      <th className="py-1 pr-2">更新时间</th>
                      <th className="py-1" />
                    </tr>
                  </thead>
                  <tbody>
                    {link.copies.map((copy) => (
                      <tr key={copy.sessionId} className="border-t border-slate-100 dark:border-slate-800">
                        <td className="py-1.5 pr-2 font-mono text-[11px] text-slate-600 dark:text-slate-300">
                          {copy.accountId}
                        </td>
                        <td className="max-w-[180px] truncate py-1.5 pr-2 font-mono text-[11px] text-slate-400 dark:text-slate-500">
                          {copy.sessionId}
                        </td>
                        <td className="py-1.5 pr-2">
                          <Badge tone={copyTone(copy.status)}>
                            {COPY_STATUS_LABEL[copy.status] ?? copy.status}
                          </Badge>
                        </td>
                        <td className="py-1.5 pr-2 font-mono text-[11px] text-slate-400 dark:text-slate-500">
                          {copy.baselineHash ?? '—'}
                        </td>
                        <td className="py-1.5 pr-2 text-[11px] text-slate-400 dark:text-slate-500">
                          {formatDateTime(copy.updatedAt)}
                        </td>
                        <td className="py-1.5 text-right">
                          <Button
                            size="sm"
                            variant="ghost"
                            loading={busy}
                            onClick={() => runSync(link, false, copy.accountId)}
                            data-testid={`link-sync-copy-${link.id}-${copy.accountId}`}
                          >
                            同步
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {result ? (
                <div
                  data-testid={`link-result-${link.id}`}
                  className={cn(
                    'mt-3 rounded-xl border px-3 py-2 text-[11px]',
                    result.ok
                      ? 'border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-200'
                      : 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200',
                  )}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span>
                      同步结果：成功 {result.results.filter((item) => item.status !== 'conflict' && item.status !== 'error').length}，
                      冲突 {result.results.filter((item) => item.status === 'conflict').length}，
                      失败 {result.failed}
                    </span>
                    {conflicted ? (
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => runSync(link, true)}
                        data-testid={`link-overwrite-${link.id}`}
                      >
                        覆盖并重试
                      </Button>
                    ) : null}
                  </div>
                  <ul className="mt-1 space-y-0.5">
                    {result.results.map((item) => (
                      <li key={`${item.accountId}-${item.sessionId}`} className="flex flex-wrap items-center gap-2">
                        <span className="font-mono">{item.accountId}</span>
                        <Badge tone={copyTone(item.status)}>
                          {COPY_STATUS_LABEL[item.status] ?? item.status}
                        </Badge>
                        {item.status === 'appended' ? <span>追加 {item.appended} 条</span> : null}
                        {item.overwritten ? <span>已覆盖</span> : null}
                        {item.conflict ? (
                          <span>
                            冲突：{String((item.conflict as Record<string, unknown>).reason ?? '基线不一致')}
                          </span>
                        ) : null}
                        {item.newBaselineHash ? (
                          <span className="font-mono text-slate-500 dark:text-slate-400">
                            新基线 {item.newBaselineHash.slice(0, 12)}…
                          </span>
                        ) : null}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </article>
          )
        })}
      </div>

      <Dialog
        open={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        title="删除关联"
        description="只删除关联记录，不会删除任何一方的会话文件。"
        dismissible={!remove.isPending}
        footer={
          <>
            <Button variant="secondary" onClick={() => setDeleteTarget(null)} disabled={remove.isPending}>
              取消
            </Button>
            <Button variant="danger" loading={remove.isPending} onClick={confirmDelete} data-testid="link-delete-confirm">
              删除
            </Button>
          </>
        }
      >
        <p className="text-sm text-slate-600 dark:text-slate-300">
          目标：<span className="font-medium">{deleteTarget?.title || deleteTarget?.sourceSessionId}</span>
        </p>
      </Dialog>
    </div>
  )
}
