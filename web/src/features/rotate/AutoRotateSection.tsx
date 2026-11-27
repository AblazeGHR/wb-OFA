import { useEffect, useMemo, useState } from 'react'
import { describeError } from '../../lib/api'
import { useNow } from '../../lib/clock'
import { formatRelative, isTerminalJobStatus } from '../../lib/format'
import type { AutoRotateSettings, RotateStrategy } from '../../lib/types'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { Switch } from '../../app/ui/Switch'
import { Skeleton } from '../../app/ui/Skeleton'
import { useToast } from '../../app/ui/toast'
import { IconAlert, IconRefresh } from '../../app/ui/icons'
import { JobProgressBanner } from '../jobs/JobProgressBanner'
import { useSettings, useSaveSettings } from '../settings/queries'
import { useRotateNow, useRotateStatus } from './queries'

const FIELD_CLASSES =
  'h-8 rounded-lg border border-slate-200 bg-white px-2.5 text-sm tabular-nums text-slate-900 ' +
  'focus:border-indigo-400 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 ' +
  'aria-[invalid=true]:border-rose-400'

/** 设置页「自动轮换」区：enabled/strategy/interval + 状态卡 + 立即轮换。 */
export function AutoRotateSection() {
  const { data, isPending, isError, error, refetch } = useSettings()
  const save = useSaveSettings()
  const status = useRotateStatus()
  const rotate = useRotateNow()
  const toast = useToast()
  const now = useNow()

  const current: AutoRotateSettings | null = useMemo(() => {
    if (!data?.autoRotate) return null
    return data.autoRotate
  }, [data])

  const [enabled, setEnabled] = useState(false)
  const [strategy, setStrategy] = useState<RotateStrategy>('soonest')
  const [interval, setIntervalValue] = useState('30')
  const [switchWhenRunning, setSwitchWhenRunning] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)

  useEffect(() => {
    if (!current || dirty) return
    setEnabled(current.enabled)
    setStrategy(current.strategy)
    setIntervalValue(String(current.intervalMinutes))
    setSwitchWhenRunning(current.switchWhenRunning ?? false)
  }, [current, dirty])

  const markDirty = () => {
    setDirty(true)
    setProblem(null)
    save.reset()
  }

  const parsedInterval = (() => {
    const text = interval.trim()
    if (!/^\d+$/.test(text)) return { ok: false as const, problem: '间隔必须是整数分钟' }
    const value = Number(text)
    if (value < 5 || value > 1440) return { ok: false as const, problem: '间隔需在 5..1440 分钟之间' }
    return { ok: true as const, value }
  })()

  const changed = current
    ? enabled !== current.enabled ||
      strategy !== current.strategy ||
      switchWhenRunning !== (current.switchWhenRunning ?? false) ||
      (parsedInterval.ok && parsedInterval.value !== current.intervalMinutes) ||
      !parsedInterval.ok
    : false

  const handleSave = () => {
    if (!current || !parsedInterval.ok) {
      setProblem(parsedInterval.ok ? null : parsedInterval.problem)
      return
    }
    const patch: Partial<AutoRotateSettings> = {}
    if (enabled !== current.enabled) patch.enabled = enabled
    if (strategy !== current.strategy) patch.strategy = strategy
    if (switchWhenRunning !== (current.switchWhenRunning ?? false)) {
      patch.switchWhenRunning = switchWhenRunning
    }
    if (parsedInterval.ok && parsedInterval.value !== current.intervalMinutes) patch.intervalMinutes = parsedInterval.value
    if (Object.keys(patch).length === 0) {
      toast.push('自动轮换没有改动', 'info')
      return
    }
    save.mutate(
      { autoRotate: patch },
      {
        onSuccess: () => {
          setDirty(false)
          toast.push('自动轮换设置已保存', 'success')
        },
        onError: (saveError) => toast.push(describeError(saveError), 'error'),
      },
    )
  }

  const run = () => {
    rotate.start()
  }

  useEffect(() => {
    const job = rotate.job
    if (!job || !isTerminalJobStatus(job.status)) return
    if (job.status === 'done') toast.push('手动轮换完成', 'success')
    else toast.push(job.message || '轮换失败', 'error')
  }, [rotate.job, toast])

  const lastResult = status.data?.lastResult ?? null
  const lastResultText = lastResult
    ? `切换 ${String(lastResult.switched ?? 0)} · 跳过 ${String(lastResult.skipped ?? 0)}${
        lastResult.reason ? ` · ${String(lastResult.reason)}` : ''
      }`
    : '还没有运行记录'

  return (
    <section
      data-testid="auto-rotate"
      className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">自动轮换</h2>
            {enabled ? <Badge tone="success">已开启</Badge> : <Badge tone="neutral">已关闭</Badge>}
            {dirty ? <Badge tone="warning">未保存</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            只作用于 CodeBuddy CLI：积分核对 → CLI 会话检测 → 切号；运行中也换号时不杀进程。
          </p>
        </div>
        <Button
          size="sm"
          variant="primary"
          loading={save.isPending}
          onClick={handleSave}
          disabled={!current || !changed || !parsedInterval.ok}
          data-testid="rotate-save"
        >
          保存自动轮换
        </Button>
      </div>

      {isError ? (
        <div role="alert" className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
          <span>无法加载设置：{describeError(error)}</span>
          <Button size="sm" variant="secondary" onClick={() => void refetch()}>
            重试
          </Button>
        </div>
      ) : null}

      {isPending ? (
        <div className="mt-3 space-y-2" aria-busy="true">
          <Skeleton className="h-8 w-full rounded-lg" />
          <Skeleton className="h-16 w-full rounded-lg" />
        </div>
      ) : null}

      {current ? (
        <div className="mt-3 grid gap-3 lg:grid-cols-2">
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
              <div className="min-w-0">
                <div className="text-sm text-slate-700 dark:text-slate-200">启用自动轮换</div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400">
                  关闭后只保留手动「立即轮换」
                </div>
              </div>
              <Switch
                checked={enabled}
                onChange={(next) => {
                  setEnabled(next)
                  markDirty()
                }}
                label="启用自动轮换"
                testId="rotate-enabled"
              />
            </div>

            <label className="block text-xs text-slate-500 dark:text-slate-400">
              选号策略
              <select
                value={strategy}
                onChange={(event) => {
                  setStrategy(event.target.value as RotateStrategy)
                  markDirty()
                }}
                aria-label="选号策略"
                data-testid="rotate-strategy"
                className={`mt-1 block w-full ${FIELD_CLASSES}`}
              >
                <option value="soonest">soonest（积分最早到期优先）</option>
                <option value="richest">richest（积分最多优先）</option>
              </select>
            </label>

            <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
              <div className="min-w-0">
                <div className="text-sm text-slate-700 dark:text-slate-200">CLI 运行中也换号</div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400">
                  开启后不跳过、不重启；当前会话仍持旧 token，新开会话生效
                </div>
              </div>
              <Switch
                checked={switchWhenRunning}
                onChange={(next) => {
                  setSwitchWhenRunning(next)
                  markDirty()
                }}
                label="CLI 运行中也换号"
                testId="rotate-switch-when-running"
              />
            </div>

            <label className="block text-xs text-slate-500 dark:text-slate-400">
              间隔（分钟，5-1440）
              <input
                value={interval}
                onChange={(event) => {
                  setIntervalValue(event.target.value)
                  markDirty()
                }}
                inputMode="numeric"
                aria-label="轮换间隔分钟"
                aria-invalid={!parsedInterval.ok}
                data-testid="rotate-interval"
                className={`mt-1 block w-28 ${FIELD_CLASSES}`}
              />
            </label>

            {problem || !parsedInterval.ok ? (
              <p role="alert" data-testid="rotate-problem" className="text-[11px] text-rose-600 dark:text-rose-400">
                {problem ?? (parsedInterval.ok ? '' : parsedInterval.problem)}
              </p>
            ) : null}

            <p className="text-[11px] text-slate-400 dark:text-slate-500">
              目标固定为 CodeBuddy CLI（不碰 IDE / VS Code / JetBrains）。
            </p>
          </div>

          <div
            data-testid="rotate-status"
            className="rounded-xl border border-slate-200 px-3 py-2 text-xs dark:border-slate-800"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-slate-700 dark:text-slate-200">轮换状态</span>
              <Button
                size="sm"
                variant="secondary"
                loading={rotate.isRunning}
                onClick={run}
                data-testid="rotate-run-now"
              >
                <IconRefresh />
                立即轮换
              </Button>
            </div>

            {status.isPending ? <Skeleton className="mt-2 h-12 w-full rounded-lg" /> : null}
            {status.isError ? (
              <p role="alert" className="mt-2 flex items-center gap-1.5 text-rose-600 dark:text-rose-400">
                <IconAlert className="h-3.5 w-3.5" />
                {describeError(status.error)}
              </p>
            ) : null}
            {status.data ? (
              <dl className="mt-2 space-y-1 text-[11px]">
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-400 dark:text-slate-500">上次运行</dt>
                  <dd className="tabular-nums text-slate-600 dark:text-slate-300">
                    {status.data.lastRunAt ? formatRelative(status.data.lastRunAt, now) : '从未运行'}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-400 dark:text-slate-500">下次计划</dt>
                  <dd className="tabular-nums text-slate-600 dark:text-slate-300">
                    {status.data.nextRunAt ? formatRelative(status.data.nextRunAt, now) : '未计划'}
                  </dd>
                </div>
                <div className="text-slate-500 dark:text-slate-400">上次结果：{lastResultText}</div>
              </dl>
            ) : null}

            {rotate.startError ? (
              <p role="alert" data-testid="rotate-error" className="mt-2 text-[11px] text-rose-600 dark:text-rose-400">
                {describeError(rotate.startError)}
              </p>
            ) : null}

            {rotate.job ? (
              <div className="mt-2">
                <JobProgressBanner
                  job={rotate.job}
                  ariaLabel="轮换进度"
                  runningLabel="正在轮换"
                  doneLabel="轮换完成"
                  testId="rotate-job"
                />
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  )
}
