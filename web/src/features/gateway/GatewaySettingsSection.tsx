import { useEffect, useRef, useState } from 'react'
import { ApiError, describeError } from '../../lib/api'
import { cn } from '../../lib/cn'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { Skeleton } from '../../app/ui/Skeleton'
import { useToast } from '../../app/ui/toast'
import { IconAlert, IconClose, IconPlus } from '../../app/ui/icons'
import { useGatewaySettings, useSaveGatewaySettings } from './queries'
import {
  MAX_ALIASES,
  RETENTION_MAX,
  RETENTION_MIN,
  aliasRowsFrom,
  parseRetention,
  validateAliasRows,
  type AliasRow,
} from './validators'

const INPUT_CLASSES =
  'h-8 rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-900 ' +
  'placeholder:text-slate-400 focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder:text-slate-500 ' +
  'aria-[invalid=true]:border-rose-400'

let aliasSeq = 0

function newAliasRow(): AliasRow {
  aliasSeq += 1
  return { key: `row-${aliasSeq}`, alias: '', target: '' }
}

function sameAliases(left: Record<string, string>, right: Record<string, string>): boolean {
  const a = Object.entries(left).sort(([x], [y]) => x.localeCompare(y))
  const b = Object.entries(right).sort(([x], [y]) => x.localeCompare(y))
  return a.length === b.length && a.every(([key, value], index) => key === b[index][0] && value === b[index][1])
}

/** 设置页“网关”区：模型别名 + 日志保留天数，独立保存（走 /api/gateway/settings）。 */
export function GatewaySettingsSection() {
  const { data, isPending, isError, error, refetch } = useGatewaySettings()
  const save = useSaveGatewaySettings()
  const toast = useToast()

  const [rows, setRows] = useState<AliasRow[]>([])
  const [retention, setRetention] = useState('')
  const [problems, setProblems] = useState<string[]>([])
  const [dirty, setDirty] = useState(false)
  const syncedRef = useRef<string | null>(null)

  useEffect(() => {
    if (!data) return
    const signature = JSON.stringify([data.modelAliases, data.logRetentionDays])
    if (syncedRef.current === signature || dirty) return
    syncedRef.current = signature
    setRows(aliasRowsFrom(data.modelAliases))
    setRetention(String(data.logRetentionDays))
  }, [data, dirty])

  const fieldError = (() => {
    if (!save.isError) return null
    const apiError = save.error instanceof ApiError ? save.error : null
    const field = typeof apiError?.details?.field === 'string' ? apiError.details.field : null
    return { field, message: describeError(save.error) }
  })()

  const markDirty = () => {
    setDirty(true)
    setProblems([])
    save.reset()
  }

  const updateRow = (key: string, patch: Partial<AliasRow>) => {
    setRows((previous) => previous.map((row) => (row.key === key ? { ...row, ...patch } : row)))
    markDirty()
  }

  const addRow = () => {
    if (rows.length >= MAX_ALIASES) return
    setRows((previous) => [...previous, newAliasRow()])
    markDirty()
  }

  const removeRow = (key: string) => {
    setRows((previous) => previous.filter((row) => row.key !== key))
    markDirty()
  }

  const handleSave = () => {
    if (!data) return
    const aliases = validateAliasRows(rows)
    const retentionParsed = parseRetention(retention, {
      min: data.limits?.logRetentionDays.min ?? RETENTION_MIN,
      max: data.limits?.logRetentionDays.max ?? RETENTION_MAX,
    })
    const nextProblems: string[] = []
    if (!aliases.ok) nextProblems.push(...aliases.problems)
    if (!retentionParsed.ok) nextProblems.push(retentionParsed.problem)
    if (nextProblems.length > 0) {
      setProblems(nextProblems)
      return
    }
    setProblems([])

    const aliasMap = aliases.ok ? aliases.aliases : {}
    const retentionValue = retentionParsed.ok ? retentionParsed.value : data.logRetentionDays
    const patch: { modelAliases?: Record<string, string>; logRetentionDays?: number } = {}
    if (!sameAliases(aliasMap, data.modelAliases)) patch.modelAliases = aliasMap
    if (retentionValue !== data.logRetentionDays) patch.logRetentionDays = retentionValue
    if (Object.keys(patch).length === 0) {
      toast.push('网关设置没有改动', 'info')
      return
    }

    save.mutate(patch, {
      onSuccess: () => {
        setDirty(false)
        syncedRef.current = null
        toast.push('网关设置已保存', 'success')
      },
      onError: (saveError) => toast.push(describeError(saveError), 'error'),
    })
  }

  return (
    <section
      data-testid="gateway-settings"
      className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">网关</h2>
            {dirty ? <Badge tone="warning">未保存</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            模型别名只影响出站模型名；日志保留天数用于清理任务（1-365 天）。
          </p>
        </div>
        <Button
          size="sm"
          variant="primary"
          loading={save.isPending}
          onClick={handleSave}
          disabled={!data}
          data-testid="gateway-settings-save"
        >
          保存网关设置
        </Button>
      </div>

      {isError ? (
        <div role="alert" className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
          <span className="flex items-center gap-1.5">
            <IconAlert className="h-3.5 w-3.5" />
            无法加载网关设置：{describeError(error)}
          </span>
          <Button size="sm" variant="secondary" onClick={() => void refetch()}>
            重试
          </Button>
        </div>
      ) : null}

      {isPending ? (
        <div className="mt-3 space-y-2" aria-busy="true">
          <Skeleton className="h-8 w-full rounded-lg" />
          <Skeleton className="h-8 w-2/3 rounded-lg" />
        </div>
      ) : null}

      {data ? (
        <div className="mt-3 space-y-3">
          <div>
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-xs font-medium text-slate-600 dark:text-slate-300">
                模型别名（最多 {data.limits?.maxAliases ?? MAX_ALIASES} 条）
              </h3>
              <Button
                size="sm"
                variant="ghost"
                onClick={addRow}
                disabled={rows.length >= (data.limits?.maxAliases ?? MAX_ALIASES)}
                data-testid="alias-add"
              >
                <IconPlus />
                添加别名
              </Button>
            </div>

            {rows.length === 0 ? (
              <p className="mt-1 text-[11px] text-slate-400 dark:text-slate-500">
                还没有别名：客户端请求的模型名会原样发往上游。
              </p>
            ) : (
              <ul className="mt-1 space-y-1.5">
                {rows.map((row, index) => (
                  <li key={row.key} className="flex items-center gap-2">
                    <input
                      value={row.alias}
                      onChange={(event) => updateRow(row.key, { alias: event.target.value })}
                      placeholder="别名，如 gpt-4o"
                      aria-label={`别名 ${index + 1}`}
                      data-testid={`alias-name-${index}`}
                      className={cn(INPUT_CLASSES, 'min-w-0 flex-1')}
                    />
                    <span className="text-slate-400">→</span>
                    <input
                      value={row.target}
                      onChange={(event) => updateRow(row.key, { target: event.target.value })}
                      placeholder="目标模型，如 hunyuan-large"
                      aria-label={`别名 ${index + 1} 的目标模型`}
                      data-testid={`alias-target-${index}`}
                      className={cn(INPUT_CLASSES, 'min-w-0 flex-1')}
                    />
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-label={`移除别名 ${row.alias || index + 1}`}
                      onClick={() => removeRow(row.key)}
                      data-testid={`alias-remove-${index}`}
                    >
                      <IconClose className="h-3.5 w-3.5" />
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <label className="flex items-center justify-between gap-3 text-xs text-slate-600 dark:text-slate-300">
            <span>
              日志保留天数
              <span className="ml-1 text-[11px] text-slate-400 dark:text-slate-500">
                {data.limits?.logRetentionDays.min ?? RETENTION_MIN}-
                {data.limits?.logRetentionDays.max ?? RETENTION_MAX}
              </span>
            </span>
            <input
              value={retention}
              onChange={(event) => {
                setRetention(event.target.value)
                markDirty()
              }}
              inputMode="numeric"
              aria-label="日志保留天数"
              data-testid="gateway-retention"
              className={cn(INPUT_CLASSES, 'w-24')}
            />
          </label>

          {problems.length > 0 ? (
            <div
              role="alert"
              data-testid="gateway-settings-problems"
              className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
            >
              <ul className="list-inside list-disc space-y-0.5">
                {problems.map((problem) => (
                  <li key={problem}>{problem}</li>
                ))}
              </ul>
            </div>
          ) : null}

          {fieldError ? (
            <p role="alert" data-testid="gateway-settings-error" className="text-[11px] text-rose-600 dark:text-rose-400">
              {fieldError.field ? `${fieldError.field}：` : ''}
              {fieldError.message}
            </p>
          ) : null}
        </div>
      ) : null}
    </section>
  )
}
