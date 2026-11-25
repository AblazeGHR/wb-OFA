import {
  formatDateTime,
  formatJobProgress,
  isTerminalJobStatus,
  jobErrorMessage,
  statusLabel,
  variantLabel,
} from '../../lib/format'
import type { Account, Job } from '../../lib/types'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { IconCheck, IconMonitor, IconRefresh, IconSpinner, IconTrash } from '../../app/ui/icons'
import { CreditsMeter } from './CreditsMeter'
import { accountInitials, statusTone } from './presentation'
import { useAccountJob } from '../jobs/useAccountJob'

export interface AccountCardProps {
  account: Account
  onDelete: (account: Account) => void
  /** 打开切号弹窗（预填该账号）。 */
  onSwitch: (account: Account) => void
}

function jobLine(job: Job | null, doneLabel: string, runningLabel: string): string | null {
  if (!job) return null
  if (!isTerminalJobStatus(job.status)) {
    return `${job.message || runningLabel} ${formatJobProgress(job)}`
  }
  if (job.status === 'done') return `${doneLabel} ${formatJobProgress(job)}`
  return jobErrorMessage(job)
}

/** 账号卡片视图：一屏能看全昵称、版本、状态、积分与数据新鲜度。 */
export function AccountCard({ account, onDelete, onSwitch }: AccountCardProps) {
  const refresh = useAccountJob('credits')
  const checkin = useAccountJob('checkin')

  const creditsLine = jobLine(refresh.job, '积分已更新', '刷新中')
  const checkinLine = jobLine(checkin.job, '签到完成', '签到中')
  const displayName = account.nickname || account.id

  return (
    <article
      data-testid={`account-card-${account.id}`}
      aria-busy={refresh.isRunning || checkin.isRunning}
      className="flex flex-col rounded-2xl border border-slate-200 bg-white p-4 shadow-sm transition-shadow hover:shadow-md dark:border-slate-800 dark:bg-slate-900"
    >
      <div className="flex items-start gap-3">
        <div
          aria-hidden="true"
          className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-slate-100 text-sm font-semibold text-slate-500 dark:bg-slate-800 dark:text-slate-300"
        >
          {accountInitials(account)}
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1.5">
            <h3 className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">
              {account.nickname || '未命名账号'}
            </h3>
            <Badge tone={account.variant === 'cn' ? 'info' : 'neutral'}>
              {variantLabel(account.variant)}
            </Badge>
            <Badge tone={statusTone(account.status)}>{statusLabel(account.status)}</Badge>
          </div>
          <p className="mt-0.5 truncate font-mono text-[11px] text-slate-400 dark:text-slate-500">
            {account.uidMasked || account.id}
          </p>
        </div>
      </div>

      <CreditsMeter account={account} />

      <dl className="mt-3 grid grid-cols-2 gap-2 border-t border-slate-100 pt-3 text-xs dark:border-slate-800">
        <div>
          <dt className="text-slate-400 dark:text-slate-500">最后签到</dt>
          <dd className="mt-0.5 tabular-nums text-slate-600 dark:text-slate-300">
            {account.lastCheckinAt ? formatDateTime(account.lastCheckinAt) : '未签到'}
          </dd>
        </div>
        <div>
          <dt className="text-slate-400 dark:text-slate-500">凭据到期</dt>
          <dd className="mt-0.5 tabular-nums text-slate-600 dark:text-slate-300">
            {account.tokenExpiresAt ? formatDateTime(account.tokenExpiresAt) : '未知'}
          </dd>
        </div>
      </dl>

      {creditsLine ? (
        <p role="status" className="mt-2 text-[11px] tabular-nums text-slate-500 dark:text-slate-400">
          {creditsLine}
        </p>
      ) : null}
      {checkinLine ? (
        <p role="status" className="mt-1 text-[11px] tabular-nums text-slate-500 dark:text-slate-400">
          {checkinLine}
        </p>
      ) : null}
      {refresh.startError || checkin.startError ? (
        <p role="alert" className="mt-2 text-[11px] text-rose-600 dark:text-rose-400">
          {refresh.startError ?? checkin.startError}
        </p>
      ) : null}

      <div className="mt-3 flex items-center gap-1.5">
        <Button
          size="sm"
          variant="secondary"
          className="flex-1 whitespace-nowrap"
          loading={refresh.isRunning}
          onClick={() => refresh.start(account.id)}
          aria-label={`刷新 ${displayName} 的积分`}
        >
          {refresh.isRunning ? <IconSpinner /> : <IconRefresh />}
          刷新积分
        </Button>
        <Button
          size="sm"
          variant="secondary"
          className="flex-1 whitespace-nowrap"
          loading={checkin.isRunning}
          onClick={() => checkin.start(account.id)}
          aria-label={`签到 ${displayName}`}
          title="立即签到"
          data-testid={`checkin-${account.id}`}
        >
          {checkin.isRunning ? <IconSpinner /> : <IconCheck />}
          签到
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className="shrink-0"
          aria-label={`删除 ${displayName}`}
          title="删除账号"
          onClick={() => onDelete(account)}
        >
          <IconTrash />
        </Button>
      </div>

      <Button
        size="sm"
        variant="secondary"
        className="mt-1.5 w-full"
        onClick={() => onSwitch(account)}
        aria-label={`切换账号到 ${displayName}`}
        title="把该账号写入所选客户端"
        data-testid={`switch-${account.id}`}
      >
        <IconMonitor />
        切换账号到客户端
      </Button>
    </article>
  )
}
