import type { ReactNode } from 'react'
import { cn } from '../../lib/cn'
import type { ClientProbe, ClientTarget } from '../../lib/types'
import {
  IconCheck,
  IconCode,
  IconJetbrains,
  IconMonitor,
  IconSpinner,
  IconTerminal,
  IconVsCode,
} from '../../app/ui/icons'
import { CLIENT_LABEL, CLIENT_TARGETS } from '../clients/presentation'

const CLIENT_MARK: Record<ClientTarget, (props: { className?: string }) => ReactNode> = {
  workbuddy: IconMonitor,
  ide: IconCode,
  cli: IconTerminal,
  vscode: IconVsCode,
  jetbrains: IconJetbrains,
}

/** 当前探测状态下的一句话（图标 tooltip 与 aria-label 共用）。 */
export function clientStatusText(probe: ClientProbe | undefined): string {
  if (!probe) return '状态未知'
  if (!probe.installed) return '未安装'
  if (!probe.runningKnown) return '运行状态未知'
  return probe.running ? '运行中' : '未运行'
}

export interface ClientIconGroupProps {
  accountId: string
  probes: ClientProbe[]
  /** 任一端的直连切号进行中：全部图标禁用，避免并发。 */
  busy: boolean
  /** 正在切换的目标端（只有它显示 spinner）。 */
  switchingTarget: ClientTarget | null
  onSwitch: (target: ClientTarget) => void
  disabled?: boolean
  className?: string
}

/**
 * 卡片头的五端客户端图标组：点击即直连切号。
 *
 * - 当前账号：主色淡底 + 右上勾角标，点击无效；
 * - 运行中：右上绿点（运行状态未知时不画点）；
 * - 未安装 / 平台不支持：置灰禁用，tooltip 说明原因；
 * - hover 时显示“客户端：状态”的浮动标签，同时保留原生 title 兜底。
 */
export function ClientIconGroup({
  accountId,
  probes,
  busy,
  switchingTarget,
  onSwitch,
  disabled = false,
  className,
}: ClientIconGroupProps) {
  return (
    <div
      className={cn('flex items-center gap-1', className)}
      role="group"
      aria-label="客户端状态"
    >
      {CLIENT_TARGETS.map((target) => {
        const probe = probes.find((client) => client.target === target)
        const active = Boolean(probe?.accountId && probe.accountId === accountId)
        const running = Boolean(probe?.installed && probe.runningKnown && probe.running)
        const unavailable = !probe || !probe.installed || !probe.supported
        const switching = switchingTarget === target
        const status = clientStatusText(probe)
        const hint = active
          ? `${CLIENT_LABEL[target]}：当前账号 · ${status}`
          : unavailable
            ? `${CLIENT_LABEL[target]}：${!probe ? '状态未知' : !probe.installed ? '未安装' : '当前平台不支持切号'}`
            : busy
              ? `${CLIENT_LABEL[target]}：切号进行中，请稍候`
              : `切换到 ${CLIENT_LABEL[target]}（${status}）`
        const Mark = CLIENT_MARK[target]

        return (
          <span key={target} className="group/client relative inline-flex">
            <button
              type="button"
              data-testid={`client-mark-${target}`}
              data-active={active || undefined}
              data-running={running ? 'true' : 'false'}
              data-busy={switching || undefined}
              aria-pressed={active}
              aria-label={hint}
              title={hint}
              disabled={disabled || unavailable || active || busy}
              onClick={() => onSwitch(target)}
              className={cn(
                'relative grid size-7 place-items-center rounded-lg border transition-colors',
                'disabled:cursor-not-allowed',
                active
                  ? 'border-indigo-300 bg-indigo-50 text-indigo-600 dark:border-indigo-400/30 dark:bg-indigo-500/10 dark:text-indigo-300'
                  : 'border-slate-200 bg-white/70 text-slate-500 hover:border-slate-300 hover:text-slate-700 dark:border-slate-800 dark:bg-slate-900/60 dark:text-slate-400 dark:hover:border-slate-700 dark:hover:text-slate-200',
                unavailable && 'opacity-40 hover:border-slate-200 hover:text-slate-500 dark:hover:border-slate-800',
              )}
            >
              {switching ? <IconSpinner className="h-3.5 w-3.5" /> : <Mark className="h-3.5 w-3.5" />}
              {active ? (
                <span
                  aria-hidden="true"
                  className="absolute -right-1 -top-1 grid size-3.5 place-items-center rounded-full bg-indigo-600 text-white dark:bg-indigo-400 dark:text-slate-950"
                >
                  <IconCheck className="h-2.5 w-2.5" />
                </span>
              ) : running ? (
                <span
                  aria-hidden="true"
                  data-testid={`client-running-${target}`}
                  className="absolute -right-0.5 -top-0.5 size-2 rounded-full bg-emerald-500 ring-2 ring-white dark:ring-slate-900"
                />
              ) : null}
            </button>
            <span
              role="tooltip"
              className="pointer-events-none absolute right-0 top-full z-30 mt-1.5 hidden whitespace-nowrap rounded-md border border-slate-200 bg-white px-2 py-1 text-[10px] font-medium text-slate-600 shadow-lg group-hover/client:block dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
            >
              {CLIENT_LABEL[target]} · {active ? `当前账号 · ${status}` : status}
            </span>
          </span>
        )
      })}
    </div>
  )
}
