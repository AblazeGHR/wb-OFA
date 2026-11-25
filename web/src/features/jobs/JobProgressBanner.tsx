import { cn } from '../../lib/cn'
import { formatJobDone, formatJobProgress, isTerminalJobStatus, jobErrorMessage } from '../../lib/format'
import type { Job } from '../../lib/types'

export interface JobProgressBannerProps {
  job: Job
  /** 无障碍名称的一部分，例如“积分刷新进度”。 */
  ariaLabel: string
  runningLabel: string
  doneLabel: string
  testId?: string
}

/** 202 + job 的进度条：同一条横幅给积分刷新与签到复用。 */
export function JobProgressBanner({
  job,
  ariaLabel,
  runningLabel,
  doneLabel,
  testId,
}: JobProgressBannerProps) {
  const running = !isTerminalJobStatus(job.status)
  const percent = job.total > 0 ? Math.min(100, Math.round((job.progress / job.total) * 100)) : 0

  return (
    <div
      className="rounded-xl border border-slate-200 bg-white px-4 py-3 shadow-sm dark:border-slate-800 dark:bg-slate-900"
      role="status"
      aria-live="polite"
      data-testid={testId}
    >
      <div className="flex items-center justify-between gap-3 text-xs">
        <span className="min-w-0 truncate text-slate-600 dark:text-slate-300">
          {running
            ? job.message || runningLabel
            : job.status === 'done'
              ? formatJobDone(job, doneLabel)
              : jobErrorMessage(job)}
        </span>
        <span className="shrink-0 tabular-nums text-slate-400 dark:text-slate-500">
          {formatJobProgress(job)}
        </span>
      </div>
      <div
        className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={job.total || 1}
        aria-valuenow={job.progress}
        aria-label={ariaLabel}
      >
        <div
          className={cn(
            'h-full rounded-full transition-[width] duration-300',
            job.status === 'error' ? 'bg-rose-500' : 'bg-indigo-500',
          )}
          style={{ width: `${percent}%` }}
        />
      </div>
    </div>
  )
}
