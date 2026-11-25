import { useMemo, useState } from 'react'
import { describeError } from '../../lib/api'
import { cn } from '../../lib/cn'
import { useNow } from '../../lib/clock'
import { formatRelative } from '../../lib/format'
import type { ClientTarget } from '../../lib/types'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Skeleton } from '../ui/Skeleton'
import { IconAlert, IconMonitor, IconRefresh } from '../ui/icons'
import { useAccounts } from '../../features/accounts/queries'
import {
  CLIENT_HINT,
  CLIENT_LABEL,
  CLIENT_TARGETS,
  RUNNING_LABEL,
  currentAccountLabel,
  findProbe,
  isSidecarUnavailable,
  runningState,
  runningTone,
} from '../../features/clients/presentation'
import { useClients } from '../../features/clients/queries'
import { SwitchDialog } from '../../features/switch/SwitchDialog'

/** 本机页：五端探测 + 逐端切号入口；sidecar 不可用时给出明确提示与重试。 */
export default function ClientsPage() {
  const { data, isPending, isError, error, refetch, isFetching } = useClients()
  const { data: accountsData } = useAccounts()
  const now = useNow()
  const [switchTarget, setSwitchTarget] = useState<ClientTarget | null>(null)

  const accounts = accountsData?.accounts ?? []
  const accountNames = useMemo(() => {
    const map = new Map<string, string>()
    for (const account of accounts) map.set(account.id, account.nickname || account.uidMasked || account.id)
    return map
  }, [accounts])

  const clients = data?.clients ?? []
  const sidecarDown = (isError && isSidecarUnavailable(error)) || data?.sidecar === 'down'
  const otherError = isError && !isSidecarUnavailable(error)
  const canSwitch = accounts.length > 0 && !sidecarDown

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">本机</h1>
            <Badge tone={sidecarDown ? 'warning' : data?.sidecar === 'ready' ? 'success' : 'neutral'}>
              sidecar {sidecarDown ? '未运行' : data?.sidecar === 'ready' ? '就绪' : '未知'}
            </Badge>
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            {data?.probedAt
              ? `探测于 ${formatRelative(data.probedAt, now)} · 切号只会在你点击时发生`
              : '本机五端客户端探测与切号'}
          </p>
        </div>

        <Button
          variant="secondary"
          loading={isFetching && !isPending}
          onClick={() => void refetch()}
          data-testid="clients-refresh"
        >
          <IconRefresh />
          重新探测
        </Button>
      </div>

      {sidecarDown ? (
        <div
          role="alert"
          data-testid="clients-sidecar-down"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
        >
          <span className="flex items-start gap-2">
            <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <span>
              sidecar 未运行：无法探测客户端或切号。主服务会尝试拉起 sidecar，稍后可重试；
              若持续失败，请确认 <code>ofa-sidecar</code> 可执行文件存在。
            </span>
          </span>
          <Button size="sm" variant="secondary" onClick={() => void refetch()} data-testid="clients-retry">
            重试
          </Button>
        </div>
      ) : null}

      {otherError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <span className="flex items-center gap-2">
            <IconAlert className="h-4 w-4 shrink-0" />
            无法探测客户端：{describeError(error)}
          </span>
          <Button size="sm" variant="secondary" onClick={() => void refetch()}>
            重试
          </Button>
        </div>
      ) : null}

      {isPending ? (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" aria-busy="true" aria-label="正在探测客户端">
          {Array.from({ length: 3 }).map((_, index) => (
            <Skeleton key={index} className="h-40 w-full rounded-2xl" />
          ))}
        </div>
      ) : null}

      {!isPending ? (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" data-testid="clients-grid">
          {CLIENT_TARGETS.map((target) => {
            const probe = findProbe(clients, target)
            const state = runningState(probe)
            const unavailable = !probe || !probe.supported
            const notInstalled = Boolean(probe) && !probe?.installed
            return (
              <article
                key={target}
                data-testid={`client-card-${target}`}
                className={cn(
                  'flex flex-col rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900',
                  unavailable && 'opacity-90',
                )}
              >
                <div className="flex items-start gap-3">
                  <div className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-300">
                    <IconMonitor className="h-4 w-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <h2 className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">
                      {CLIENT_LABEL[target]}
                    </h2>
                    <p className="mt-0.5 truncate text-[11px] text-slate-500 dark:text-slate-400">
                      {CLIENT_HINT[target]}
                    </p>
                  </div>
                </div>

                <div className="mt-3 flex flex-wrap gap-1.5">
                  <Badge tone={probe?.installed ? 'success' : 'neutral'}>
                    {probe?.installed ? '已安装' : '未安装'}
                  </Badge>
                  <Badge tone={runningTone(state)}>{RUNNING_LABEL[state]}</Badge>
                  {probe && !probe.supported ? <Badge tone="warning">不支持切号</Badge> : null}
                </div>

                <dl className="mt-3 space-y-1.5 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <dt className="text-slate-400 dark:text-slate-500">当前账号</dt>
                    <dd className="truncate text-slate-600 dark:text-slate-300" data-testid={`client-account-${target}`}>
                      {currentAccountLabel(probe, accountNames)}
                    </dd>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <dt className="text-slate-400 dark:text-slate-500">版本</dt>
                    <dd className="font-mono text-[11px] text-slate-600 dark:text-slate-300">
                      {probe?.version ? `v${probe.version}` : '未知'}
                    </dd>
                  </div>
                </dl>

                {probe && !probe.supported && typeof probe.detail?.reason === 'string' ? (
                  <p className="mt-2 text-[11px] text-amber-600 dark:text-amber-400">{probe.detail.reason}</p>
                ) : null}

                <div className="mt-auto pt-3">
                  <Button
                    size="sm"
                    variant="secondary"
                    className="w-full"
                    disabled={unavailable || notInstalled || !canSwitch}
                    onClick={() => setSwitchTarget(target)}
                    title={
                      unavailable
                        ? '当前平台或该客户端不支持切号'
                        : notInstalled
                          ? '客户端未安装，无法切号'
                          : accounts.length === 0
                            ? '先在账号页登录一个账号'
                            : undefined
                    }
                    data-testid={`client-switch-${target}`}
                  >
                    切到此端
                  </Button>
                  {accounts.length === 0 ? (
                    <p className="mt-1.5 text-[11px] text-slate-400 dark:text-slate-500">
                      先到「账号」页登录一个账号
                    </p>
                  ) : notInstalled ? (
                    <p className="mt-1.5 text-[11px] text-slate-400 dark:text-slate-500">
                      客户端未安装，无法切号
                    </p>
                  ) : null}
                </div>
              </article>
            )
          })}
        </div>
      ) : null}

      <p className="text-[11px] text-slate-400 dark:text-slate-500">
        切号会写入所选客户端自身的登录文件；界面不展示 token，也不会在后台自动切换。
      </p>

      <SwitchDialog
        open={switchTarget !== null}
        target={switchTarget ?? undefined}
        onClose={() => setSwitchTarget(null)}
      />
    </div>
  )
}
