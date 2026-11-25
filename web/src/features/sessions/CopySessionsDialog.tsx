import { useEffect, useMemo, useState } from 'react'
import { Dialog } from '../../app/ui/Dialog'
import { Button } from '../../app/ui/Button'
import { Badge } from '../../app/ui/Badge'
import { Switch } from '../../app/ui/Switch'
import { IconAlert } from '../../app/ui/icons'
import { useAccounts } from '../accounts/queries'
import { JobProgressBanner } from '../jobs/JobProgressBanner'
import { useJobToast } from '../jobs/useJobToast'
import { isTerminalJobStatus } from '../../lib/format'
import { cn } from '../../lib/cn'
import type { SessionsClient } from '../../lib/types'
import { describeCopyJobError } from '../switch/errors'
import { SESSION_CLIENT_LABEL, COPY_STATUS_LABEL, copyStatusTone, readCopyResult } from './presentation'
import { useSessionCopyJob } from './queries'

const SELECT_CLASSES =
  'h-9 w-full rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-700 ' +
  'focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200'

export interface CopySessionsDialogProps {
  open: boolean
  onClose: () => void
  client: SessionsClient
  fromAccountId: string
  sessionIds: string[]
  /** id → 标题，仅用于展示。 */
  titles: Map<string, string>
}

/** 会话复制弹窗：目标账号 + 会话清单 + 重启开关 → job 进度与逐条结果。 */
export function CopySessionsDialog({
  open,
  onClose,
  client,
  fromAccountId,
  sessionIds,
  titles,
}: CopySessionsDialogProps) {
  const { data: accountsData } = useAccounts()
  const accounts = accountsData?.accounts ?? []
  const targets = useMemo(
    () => accounts.filter((account) => account.id !== fromAccountId),
    [accounts, fromAccountId],
  )

  const [targetId, setTargetId] = useState('')
  const [restart, setRestart] = useState(true)
  const controller = useSessionCopyJob()

  useEffect(() => {
    if (!open) return
    controller.reset()
    setTargetId('')
    setRestart(true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, fromAccountId])

  // 账号列表异步到达：选中项缺失时补第一个可用的目标账号
  useEffect(() => {
    if (!open) return
    if (targetId && targets.some((account) => account.id === targetId)) return
    const fallback = targets[0]?.id
    if (fallback) setTargetId(fallback)
  }, [open, targetId, targets])

  useJobToast(controller.job, '会话复制完成')

  const job = controller.job
  const running = controller.isRunning
  const finished = job !== null && isTerminalJobStatus(job.status)
  const failed = finished && job.status !== 'done'
  const result = readCopyResult(job)
  const sourceName = accounts.find((account) => account.id === fromAccountId)?.nickname || fromAccountId

  const submit = () => {
    if (!targetId || running || sessionIds.length === 0) return
    controller.start({
      client,
      fromAccountId,
      toAccountId: targetId,
      sessionIds,
      options: { restart },
    })
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="复制会话"
      description="把源账号的会话复制到目标账号；源会话不变，重复复制会返回“已存在”。"
      dismissible={!running}
      className="max-w-lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={running} data-testid="copy-close">
            关闭
          </Button>
          <Button
            variant="primary"
            onClick={submit}
            loading={running}
            disabled={!targetId || running || sessionIds.length === 0}
            data-testid="copy-submit"
          >
            {running ? '复制中…' : `复制 ${sessionIds.length} 个会话`}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <div className="rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-600 dark:border-slate-800 dark:text-slate-300">
          源账号：<span className="font-medium">{sourceName}</span>
          <span className="mx-1 text-slate-400">·</span>
          {SESSION_CLIENT_LABEL[client]}
        </div>

        {targets.length === 0 ? (
          <p className="text-xs text-amber-600 dark:text-amber-400">
            需要至少两个账号：先到「账号」页再登录一个账号作为复制目标。
          </p>
        ) : (
          <label className="block text-xs text-slate-500 dark:text-slate-400">
            目标账号
            <select
              value={targetId}
              onChange={(event) => setTargetId(event.target.value)}
              aria-label="选择复制目标账号"
              data-testid="copy-target"
              className={`mt-1 ${SELECT_CLASSES}`}
            >
              {targets.map((account) => (
                <option key={account.id} value={account.id}>
                  {account.nickname || account.id}（{account.variant === 'cn' ? '国内版' : '国际版'}）
                </option>
              ))}
            </select>
          </label>
        )}

        <div>
          <div className="text-xs text-slate-500 dark:text-slate-400">
            将复制 {sessionIds.length} 个会话
          </div>
          <ul
            data-testid="copy-session-list"
            className="mt-1 max-h-32 space-y-1 overflow-y-auto rounded-lg bg-slate-50 px-3 py-2 text-[11px] text-slate-600 dark:bg-slate-800/60 dark:text-slate-300"
          >
            {sessionIds.map((id) => (
              <li key={id} className="truncate">
                {titles.get(id) ?? id}
                <span className="ml-1 font-mono text-slate-400 dark:text-slate-500">{id}</span>
              </li>
            ))}
          </ul>
        </div>

        <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
          <div className="min-w-0">
            <div className="text-sm text-slate-700 dark:text-slate-200">复制后重启客户端</div>
            <div className="text-[11px] text-slate-500 dark:text-slate-400">
              关闭时只写文件，需要手动重启客户端
            </div>
          </div>
          <Switch checked={restart} onChange={setRestart} label="复制后重启客户端" testId="copy-restart" />
        </div>

        {controller.startError ? (
          <p role="alert" data-testid="copy-error" className="text-xs text-rose-600 dark:text-rose-400">
            {controller.startError}
          </p>
        ) : null}

        {job ? (
          <JobProgressBanner
            job={job}
            ariaLabel="会话复制进度"
            runningLabel="正在复制会话"
            doneLabel="会话复制完成"
            testId="copy-job-banner"
          />
        ) : null}

        {failed && job ? (
          <p role="alert" data-testid="copy-job-error" className="text-xs text-rose-600 dark:text-rose-400">
            {describeCopyJobError(job)}
          </p>
        ) : null}

        {result ? (
          <div className="space-y-2" data-testid="copy-result">
            <div className="text-xs text-slate-500 dark:text-slate-400">
              成功 {result.copiedCount} 个，失败 {result.errorCount} 个
            </div>
            <ul className="max-h-40 space-y-1 overflow-y-auto text-[11px]">
              {result.copies.map((item) => (
                <li
                  key={`${item.sourceId}-${item.status}`}
                  className="flex items-center justify-between gap-2 rounded-lg border border-slate-200 px-2.5 py-1.5 dark:border-slate-800"
                >
                  <span className="min-w-0 flex-1 truncate font-mono text-slate-600 dark:text-slate-300">
                    {item.sourceId}
                  </span>
                  {item.status === 'error' ? (
                    <span className="min-w-0 flex-1 truncate text-rose-600 dark:text-rose-400">
                      {item.error?.message ?? '失败'}
                    </span>
                  ) : (
                    <span className="min-w-0 flex-1 truncate font-mono text-slate-400 dark:text-slate-500">
                      → {item.newId}
                    </span>
                  )}
                  <Badge tone={copyStatusTone(item.status)}>{COPY_STATUS_LABEL[item.status]}</Badge>
                </li>
              ))}
            </ul>

            {result.linkSuggestion ? (
              <div
                data-testid="copy-link-suggestion"
                className={cn(
                  'rounded-lg border border-dashed border-slate-300 px-3 py-2 text-[11px] leading-relaxed',
                  'text-slate-500 dark:border-slate-700 dark:text-slate-400',
                )}
              >
                <div className="font-medium text-slate-600 dark:text-slate-300">
                  关联建议（仅展示，暂不落库）
                </div>
                <div className="mt-1 font-mono">
                  {result.linkSuggestion.client} · 源 {result.linkSuggestion.sourceAccountId}
                </div>
                <ul className="mt-1 space-y-0.5 font-mono">
                  {result.linkSuggestion.copies.map((copy) => (
                    <li key={`${copy.accountId}-${copy.sessionId}`} className="truncate">
                      → {copy.accountId} / {copy.sessionId}
                    </li>
                  ))}
                </ul>
              </div>
            ) : (
              <p className="flex items-center gap-1.5 text-[11px] text-slate-400 dark:text-slate-500">
                <IconAlert className="h-3.5 w-3.5" />
                本次没有返回关联建议
              </p>
            )}
          </div>
        ) : null}
      </div>
    </Dialog>
  )
}
