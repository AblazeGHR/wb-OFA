import { useState } from 'react'
import { describeError } from '../../lib/api'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { Skeleton } from '../../app/ui/Skeleton'
import { Switch } from '../../app/ui/Switch'
import { useToast } from '../../app/ui/toast'
import { IconAlert } from '../../app/ui/icons'
import { useAutostart, useSetAutostart } from './autostart'

/**
 * 设置页「启动」区：登录 Windows 后自动启动 OFA。
 *
 * 只做当前用户级自启（HKCU Run），不申请管理员权限，也不改数据目录；
 * 非 Windows 平台由后端返回 supported=false，开关置灰并说明“仅 Windows”。
 */
export function AutostartSection() {
  const { data, isPending, isError, error, refetch } = useAutostart()
  const save = useSetAutostart()
  const toast = useToast()
  const [problem, setProblem] = useState<string | null>(null)

  const supported = data?.supported ?? false
  const enabled = data?.enabled ?? false
  const disabled = !data || !supported || save.isPending

  const toggle = (next: boolean) => {
    setProblem(null)
    save.mutate(next, {
      onSuccess: (response) => {
        toast.push(response.enabled ? '已开启开机自启' : '已关闭开机自启', 'success')
      },
      onError: (saveError) => {
        const message = describeError(saveError)
        setProblem(message)
        toast.push(message, 'error')
      },
    })
  }

  return (
    <section
      data-testid="autostart-section"
      className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">启动</h2>
            {data ? (
              enabled ? (
                <Badge tone="success">已开启</Badge>
              ) : (
                <Badge tone="neutral">已关闭</Badge>
              )
            ) : null}
            {data && !supported ? <Badge tone="warning">仅 Windows</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            当前用户级自启，无需管理员权限；只新增一条登录启动项，数据目录保持不变。
          </p>
        </div>

        <Switch
          checked={enabled}
          onChange={toggle}
          label="登录 Windows 后自动启动 OFA"
          disabled={disabled}
          testId="autostart-switch"
        />
      </div>

      {isError ? (
        <div
          role="alert"
          data-testid="autostart-error"
          className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <span className="flex items-center gap-1.5">
            <IconAlert className="h-3.5 w-3.5 shrink-0" />
            无法读取开机自启状态：{describeError(error)}
          </span>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void refetch()}
            data-testid="autostart-retry"
          >
            重试
          </Button>
        </div>
      ) : null}

      {isPending && !isError ? <Skeleton className="mt-3 h-8 w-full rounded-lg" /> : null}

      {data && !supported ? (
        <p
          data-testid="autostart-unsupported"
          className="mt-3 text-[11px] text-slate-500 dark:text-slate-400"
        >
          仅 Windows 支持：{data.detail?.trim() || '当前平台没有登录自启机制'}。
        </p>
      ) : null}

      {save.isPending ? (
        <p className="mt-3 text-[11px] text-slate-400 dark:text-slate-500">正在写入登录项…</p>
      ) : null}

      {problem ? (
        <p
          role="alert"
          data-testid="autostart-save-error"
          className="mt-3 text-[11px] text-rose-600 dark:text-rose-400"
        >
          {problem}
        </p>
      ) : null}
    </section>
  )
}
