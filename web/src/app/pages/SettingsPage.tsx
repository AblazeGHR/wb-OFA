import { useEffect, useRef, useState } from 'react'
import { describeError, isUnauthorized } from '../../lib/api'
import { cn } from '../../lib/cn'
import { useTheme } from '../../lib/theme'
import type { ScheduleKind, Settings } from '../../lib/types'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Skeleton } from '../ui/Skeleton'
import { Switch } from '../ui/Switch'
import { useToast } from '../ui/toast'
import { IconAlert, IconClose, IconPlus } from '../ui/icons'
import {
  AUTO_REFRESH_MAX_MINUTES,
  AUTO_REFRESH_MIN_MINUTES,
  CACHE_TTL_MAX_SEC,
  CACHE_TTL_MIN_SEC,
  MAX_TIMES_PER_SCHEDULE,
  SCHEDULE_HINT,
  SCHEDULE_KINDS,
  SCHEDULE_LABEL,
  STALE_MAX_SEC,
  STALE_MIN_SEC,
  addTime,
  cloneSettings,
  diffSettings,
  parseMinutesInput,
  parseSecondsInput,
  parseTimeInput,
  patchSize,
  removeTime,
  validateSettingsDraft,
} from '../../features/settings/draft'
import { useSaveSettings, useSettings } from '../../features/settings/queries'
import { ThemePicker } from '../../features/settings/ThemePicker'
import { GatewaySettingsSection } from '../../features/gateway/GatewaySettingsSection'
import { AutoRotateSection } from '../../features/rotate/AutoRotateSection'
import { AutostartSection } from '../../features/settings/AutostartSection'
import { AdminTokenPrompt } from '../../features/system/AdminTokenPrompt'

const INPUT_CLASSES =
  'h-8 rounded-lg border border-slate-200 bg-white px-2.5 text-sm tabular-nums text-slate-900 ' +
  'placeholder:text-slate-400 focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder:text-slate-500 ' +
  'aria-[invalid=true]:border-rose-400 dark:aria-[invalid=true]:border-rose-500'

const EMPTY_TIME_INPUTS: Record<ScheduleKind, string> = {
  checkin: '',
  keepalive: '',
  active: '',
}

/** 设置页：外观三态 + 签到/保活/活跃调度（HH:MM）+ 积分缓存两段阈值；只提交改动项。 */
export default function SettingsPage() {
  const { data, isPending, isError, error, refetch } = useSettings()
  const saveMutation = useSaveSettings()
  const { mode, setMode } = useTheme()
  const toast = useToast()

  const [draft, setDraft] = useState<Settings | null>(null)
  const [timeInputs, setTimeInputs] = useState<Record<ScheduleKind, string>>(EMPTY_TIME_INPUTS)
  const [cacheTtlInput, setCacheTtlInput] = useState('')
  const [staleInput, setStaleInput] = useState('')
  const [autoRefreshInput, setAutoRefreshInput] = useState('')
  const syncedRef = useRef<string | null>(null)

  const current = data ?? null
  const value = draft ?? current

  // 服务端下发的秒数同步到输入框；用户开始编辑（draft 非空）后不再覆盖
  useEffect(() => {
    if (!current || draft) return
    const signature = `${current.credits.cacheTtlSec}/${current.credits.staleSec}/${current.credits.autoRefreshMinutes ?? 0}`
    if (syncedRef.current === signature) return
    syncedRef.current = signature
    setCacheTtlInput(String(current.credits.cacheTtlSec))
    setStaleInput(String(current.credits.staleSec))
    setAutoRefreshInput(String(current.credits.autoRefreshMinutes ?? 0))
  }, [current, draft])

  const updateScheduler = (kind: ScheduleKind, patch: { enabled?: boolean; times?: string[] }) => {
    if (!value) return
    const next = cloneSettings(value)
    next.scheduler[kind] = { ...next.scheduler[kind], ...patch }
    setDraft(next)
  }

  const updateCredits = (patch: {
    cacheTtlSec?: number
    staleSec?: number
    autoRefreshMinutes?: number
  }) => {
    if (!value) return
    const next = cloneSettings(value)
    next.credits = { ...next.credits, ...patch }
    setDraft(next)
  }

  const handleCacheTtlChange = (raw: string) => {
    setCacheTtlInput(raw)
    const parsed = parseSecondsInput(raw, { min: CACHE_TTL_MIN_SEC, max: CACHE_TTL_MAX_SEC })
    if (parsed.ok) updateCredits({ cacheTtlSec: parsed.value })
  }

  const handleStaleChange = (raw: string) => {
    setStaleInput(raw)
    const parsed = parseSecondsInput(raw, { min: STALE_MIN_SEC, max: STALE_MAX_SEC })
    if (parsed.ok) updateCredits({ staleSec: parsed.value })
  }

  const handleAutoRefreshChange = (raw: string) => {
    setAutoRefreshInput(raw)
    const parsed = parseMinutesInput(raw)
    if (parsed.ok) updateCredits({ autoRefreshMinutes: parsed.value })
  }

  const handleAddTime = (kind: ScheduleKind) => {
    if (!value) return
    const parsed = parseTimeInput(timeInputs[kind])
    if (!parsed.ok) return
    if (value.scheduler[kind].times.length >= MAX_TIMES_PER_SCHEDULE) return
    updateScheduler(kind, { times: addTime(value.scheduler[kind].times, parsed.value) })
    setTimeInputs((previous) => ({ ...previous, [kind]: '' }))
  }

  const handleReset = () => {
    setDraft(null)
    saveMutation.reset()
    setTimeInputs(EMPTY_TIME_INPUTS)
    if (current) {
      setCacheTtlInput(String(current.credits.cacheTtlSec))
      setStaleInput(String(current.credits.staleSec))
      setAutoRefreshInput(String(current.credits.autoRefreshMinutes ?? 0))
    }
  }

  const patch = current && value ? diffSettings(current, value) : {}
  const changedCount = patchSize(patch)
  const problems = value ? validateSettingsDraft(value) : []

  const timeErrors = SCHEDULE_KINDS.map((kind) => {
    const text = timeInputs[kind].trim()
    if (text.length === 0) return null
    const parsed = parseTimeInput(text)
    return parsed.ok ? null : parsed.message
  })
  const hasTimeError = timeErrors.some((message) => message !== null)

  const cacheTtlParsed = parseSecondsInput(cacheTtlInput, {
    min: CACHE_TTL_MIN_SEC,
    max: CACHE_TTL_MAX_SEC,
  })
  const cacheTtlError =
    cacheTtlInput.trim().length === 0 || cacheTtlParsed.ok ? null : cacheTtlParsed.message
  const staleParsed = parseSecondsInput(staleInput, { min: STALE_MIN_SEC, max: STALE_MAX_SEC })
  const staleError = staleInput.trim().length === 0 || staleParsed.ok ? null : staleParsed.message
  const autoRefreshParsed = parseMinutesInput(autoRefreshInput)
  const autoRefreshError = autoRefreshParsed.ok ? null : autoRefreshParsed.message

  const canSave =
    Boolean(current) &&
    changedCount > 0 &&
    problems.length === 0 &&
    !hasTimeError &&
    !cacheTtlError &&
    !staleError &&
    !autoRefreshError &&
    !saveMutation.isPending

  const handleSave = () => {
    if (!canSave) return
    saveMutation.reset()
    saveMutation.mutate(patch, {
      onSuccess: () => {
        setDraft(null)
        toast.push(`设置已保存（${changedCount} 项）`, 'success')
      },
      onError: (saveError) => toast.push(describeError(saveError), 'error'),
    })
  }

  return (
    <div className="mx-auto max-w-4xl space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">设置</h1>
            {changedCount > 0 ? <Badge tone="warning">{changedCount} 项未保存</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            调度与积分缓存配置，保存后立即生效；只提交改动项。
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button
            variant="secondary"
            onClick={handleReset}
            disabled={changedCount === 0 || saveMutation.isPending}
            data-testid="settings-reset"
          >
            重置
          </Button>
          <Button
            variant="primary"
            onClick={handleSave}
            loading={saveMutation.isPending}
            disabled={!canSave}
            data-testid="settings-save"
          >
            保存
          </Button>
        </div>
      </div>

      {isError ? (
        <div
          role="alert"
          className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2">
              <IconAlert className="h-4 w-4 shrink-0" />
              无法加载设置：{describeError(error)}
            </span>
            <Button size="sm" variant="secondary" onClick={() => void refetch()}>
              重试
            </Button>
          </div>
          {isUnauthorized(error) ? <AdminTokenPrompt onRetried={() => void refetch()} /> : null}
        </div>
      ) : null}

      {saveMutation.isError ? (
        <div
          role="alert"
          data-testid="settings-save-error"
          className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <div className="flex items-start gap-2">
            <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <span>保存失败：{describeError(saveMutation.error)}</span>
          </div>
          {isUnauthorized(saveMutation.error) ? <AdminTokenPrompt /> : null}
        </div>
      ) : null}

      {isPending || !value ? (
        <div className="space-y-4" aria-busy="true" aria-label="正在载入设置">
          <Skeleton className="h-28 w-full rounded-2xl" />
          <Skeleton className="h-48 w-full rounded-2xl" />
        </div>
      ) : (
        <>
          <section className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
            <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">外观</h2>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              夜晚主题使用深中性底色，不追求纯黑；偏好保存在本机，切换即时生效。
            </p>
            <div className="mt-3">
              <ThemePicker mode={mode} onChange={setMode} />
            </div>
          </section>

          <section aria-label="自动任务调度" className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                自动任务调度
              </h2>
              <span className="text-[11px] text-slate-400 dark:text-slate-500">
                HH:MM 24 小时制，升序去重，每组最多 {MAX_TIMES_PER_SCHEDULE} 个
              </span>
            </div>

            <div className="grid gap-3 md:grid-cols-3">
              {SCHEDULE_KINDS.map((kind, index) => {
                const group = value.scheduler[kind]
                const atLimit = group.times.length >= MAX_TIMES_PER_SCHEDULE
                return (
                  <div
                    key={kind}
                    data-testid={`schedule-${kind}`}
                    className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <h3 className="text-sm font-medium text-slate-900 dark:text-slate-100">
                          {SCHEDULE_LABEL[kind]}
                        </h3>
                        <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500 dark:text-slate-400">
                          {SCHEDULE_HINT[kind]}
                        </p>
                      </div>
                      <Switch
                        checked={group.enabled}
                        onChange={(next) => updateScheduler(kind, { enabled: next })}
                        label={`${SCHEDULE_LABEL[kind]}开关`}
                        testId={`schedule-switch-${kind}`}
                      />
                    </div>

                    <div className="mt-3 flex flex-wrap gap-1.5">
                      {group.times.length === 0 ? (
                        <span className="text-[11px] text-slate-400 dark:text-slate-500">
                          尚未设置时刻
                        </span>
                      ) : (
                        group.times.map((time) => (
                          <span
                            key={time}
                            className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2 py-0.5 text-xs tabular-nums text-slate-600 dark:bg-slate-800 dark:text-slate-300"
                          >
                            {time}
                            <button
                              type="button"
                              aria-label={`移除 ${SCHEDULE_LABEL[kind]} ${time}`}
                              title={group.times.length <= 1 ? '至少保留 1 个时刻' : '移除'}
                              disabled={group.times.length <= 1}
                              onClick={() => updateScheduler(kind, { times: removeTime(group.times, time) })}
                              className="text-slate-400 transition-colors hover:text-rose-500 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:text-slate-400"
                            >
                              <IconClose className="h-3 w-3" />
                            </button>
                          </span>
                        ))
                      )}
                    </div>

                    <div className="mt-3 flex items-center gap-2">
                      <input
                        type="text"
                        inputMode="numeric"
                        value={timeInputs[kind]}
                        onChange={(event) =>
                          setTimeInputs((previous) => ({ ...previous, [kind]: event.target.value }))
                        }
                        onKeyDown={(event) => {
                          if (event.key === 'Enter') {
                            event.preventDefault()
                            handleAddTime(kind)
                          }
                        }}
                        placeholder="09:30"
                        aria-label={`添加${SCHEDULE_LABEL[kind]}时刻`}
                        aria-invalid={Boolean(timeErrors[index])}
                        data-testid={`schedule-input-${kind}`}
                        className={cn(INPUT_CLASSES, 'w-24')}
                      />
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => handleAddTime(kind)}
                        disabled={Boolean(timeErrors[index]) || atLimit || timeInputs[kind].trim().length === 0}
                        aria-label={`添加${SCHEDULE_LABEL[kind]}时刻`}
                        data-testid={`schedule-add-${kind}`}
                      >
                        <IconPlus />
                        添加
                      </Button>
                    </div>
                    {timeErrors[index] ? (
                      <p role="alert" className="mt-1.5 text-[11px] text-rose-600 dark:text-rose-400">
                        {timeErrors[index]}
                      </p>
                    ) : null}
                    {atLimit ? (
                      <p className="mt-1.5 text-[11px] text-amber-600 dark:text-amber-400">
                        已达每组上限 {MAX_TIMES_PER_SCHEDULE} 个时刻
                      </p>
                    ) : null}
                  </div>
                )
              })}
            </div>
          </section>

          <section className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
            <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">积分缓存</h2>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              缓存有效期决定多久回源一次；超过过期阈值仍未刷新时，界面显示“已过期 + 时间”而不是转圈。
            </p>

            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <label className="flex items-center justify-between gap-2 text-xs text-slate-600 dark:text-slate-300">
                <span className="min-w-0">
                  缓存有效期
                  <span className="ml-1 text-[11px] text-slate-400 dark:text-slate-500">cacheTtlSec</span>
                </span>
                <span className="flex items-center gap-1.5">
                  <input
                    type="number"
                    min={CACHE_TTL_MIN_SEC}
                    max={CACHE_TTL_MAX_SEC}
                    step={1}
                    inputMode="numeric"
                    value={cacheTtlInput}
                    onChange={(event) => handleCacheTtlChange(event.target.value)}
                    aria-label="积分缓存有效期（秒）"
                    aria-invalid={Boolean(cacheTtlError)}
                    data-testid="settings-cache-ttl"
                    className={cn(INPUT_CLASSES, 'w-24')}
                  />
                  <span className="text-slate-400 dark:text-slate-500">秒</span>
                </span>
              </label>

              <label className="flex items-center justify-between gap-2 text-xs text-slate-600 dark:text-slate-300">
                <span className="min-w-0">
                  过期阈值
                  <span className="ml-1 text-[11px] text-slate-400 dark:text-slate-500">staleSec</span>
                </span>
                <span className="flex items-center gap-1.5">
                  <input
                    type="number"
                    min={STALE_MIN_SEC}
                    max={STALE_MAX_SEC}
                    step={1}
                    inputMode="numeric"
                    value={staleInput}
                    onChange={(event) => handleStaleChange(event.target.value)}
                    aria-label="积分过期阈值（秒）"
                    aria-invalid={Boolean(staleError)}
                    data-testid="settings-stale-sec"
                    className={cn(INPUT_CLASSES, 'w-24')}
                  />
                  <span className="text-slate-400 dark:text-slate-500">秒</span>
                </span>
              </label>

              <label className="flex items-start justify-between gap-3 text-xs text-slate-600 sm:col-span-2 dark:text-slate-300">
                <span className="min-w-0">
                  自动刷新积分
                  <span className="ml-1 text-[11px] text-slate-400 dark:text-slate-500">
                    autoRefreshMinutes
                  </span>
                  <span className="mt-0.5 block text-[11px] leading-relaxed text-slate-400 dark:text-slate-500">
                    0 = 关闭；开启后每 N 分钟自动刷新全部账号积分，结果进入任务记录
                  </span>
                </span>
                <span className="flex shrink-0 items-center gap-1.5 pt-0.5">
                  <input
                    type="number"
                    min={AUTO_REFRESH_MIN_MINUTES}
                    max={AUTO_REFRESH_MAX_MINUTES}
                    step={1}
                    inputMode="numeric"
                    value={autoRefreshInput}
                    onChange={(event) => handleAutoRefreshChange(event.target.value)}
                    aria-label="自动刷新积分周期（分钟）"
                    aria-invalid={Boolean(autoRefreshError)}
                    data-testid="settings-auto-refresh"
                    className={cn(INPUT_CLASSES, 'w-24')}
                  />
                  <span className="text-slate-400 dark:text-slate-500">分钟</span>
                </span>
              </label>
            </div>

            {cacheTtlError || staleError || autoRefreshError ? (
              <p role="alert" className="mt-2 text-[11px] text-rose-600 dark:text-rose-400">
                {cacheTtlError ?? staleError ?? autoRefreshError}
              </p>
            ) : null}

            <p className="mt-2 text-[11px] text-slate-400 dark:text-slate-500">
              缓存有效期 {CACHE_TTL_MIN_SEC}-{CACHE_TTL_MAX_SEC} 秒，过期阈值 {STALE_MIN_SEC}-
              {STALE_MAX_SEC} 秒，自动刷新周期 {AUTO_REFRESH_MIN_MINUTES}-{AUTO_REFRESH_MAX_MINUTES}{' '}
              分钟（与后端校验范围一致）；阈值通常不小于缓存有效期。
            </p>
          </section>

          <GatewaySettingsSection />

          <AutoRotateSection />

          <AutostartSection />

          {problems.length > 0 ? (
            <div
              role="alert"
              data-testid="settings-problems"
              className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
            >
              <p className="font-medium">保存前请先修正：</p>
              <ul className="mt-1 list-inside list-disc space-y-0.5">
                {problems.map((problem) => (
                  <li key={problem}>{problem}</li>
                ))}
              </ul>
            </div>
          ) : null}

          <p className="text-[11px] text-slate-400 dark:text-slate-500">
            管理端 token 由环境变量 OFA_ADMIN_TOKEN 控制，界面不展示、不回显；请求只携带 Authorization 头。
          </p>
        </>
      )}
    </div>
  )
}
