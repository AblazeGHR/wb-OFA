import { cn } from '../../lib/cn'
import type { ClientProbe, ClientTarget, Variant } from '../../lib/types'
import { IconCheck, IconSpinner } from '../../app/ui/icons'
import {
  CodeBuddyAiIdeMark,
  CodeBuddyCnIdeMark,
  CodeBuddyMark,
  JetbrainsMark,
  VscodeExtAiMark,
  VscodeExtMark,
  WorkBuddyAiMark,
  WorkBuddyMark,
} from '../../app/ui/ProductMarks'
import { CLIENT_LABEL, CLIENT_TARGETS } from '../clients/presentation'

/** 每个端按账号档位选择官方图标（国际版带 INTL 角标），与 wb-switch 一致。 */
function markFor(target: ClientTarget, variant: Variant) {
  const ai = variant === 'ai'
  switch (target) {
    case 'workbuddy':
      return ai ? WorkBuddyAiMark : WorkBuddyMark
    case 'ide':
      return ai ? CodeBuddyAiIdeMark : CodeBuddyCnIdeMark
    case 'vscode':
      return ai ? VscodeExtAiMark : VscodeExtMark
    case 'jetbrains':
      return JetbrainsMark
    case 'cli':
      return CodeBuddyMark
  }
}

/** `accountId`（旧字段）或 `accountIds`（新字段）任一命中即视为当前账号。 */
export function probeHasAccount(probe: ClientProbe | undefined, accountId: string): boolean {
  if (!probe) return false
  if (probe.accountId && probe.accountId === accountId) return true
  return Boolean(probe.accountIds?.includes(accountId))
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
  variant: Variant
  probes: ClientProbe[]
  /** 任一端的直连切号进行中：全部图标禁用，避免并发。 */
  busy: boolean
  /** 正在切换的目标端（只有它显示 spinner）。 */
  switchingTarget: ClientTarget | null
  onSwitch: (target: ClientTarget) => void
  /** 点击已点亮的端：退出该应用登录。 */
  onLogout: (target: ClientTarget) => void
  disabled?: boolean
  className?: string
}

/**
 * 卡片头的五端客户端图标组：非当前端点击直连切号，当前端点击退出该应用登录。
 *
 * - **当前账号：绿色描边/淡绿底 + 右上绿色勾角标**（wb-switch 同款结构，
 *   只把主色换成绿色，避免与 OFA 的靛蓝主色混淆）；
 * - 运行中：右上绿点（运行状态未知时不画点）；
 * - 未安装 / 平台不支持：置灰禁用，tooltip 说明原因；
 * - hover 时显示“客户端：状态”的浮动标签，同时保留原生 title 兜底。
 */
export function ClientIconGroup({
  accountId,
  variant,
  probes,
  busy,
  switchingTarget,
  onSwitch,
  onLogout,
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
        const active = probeHasAccount(probe, accountId)
        const running = Boolean(probe?.installed && probe.runningKnown && probe.running)
        const unavailable = !probe || !probe.installed || !probe.supported
        const switching = switchingTarget === target
        const status = clientStatusText(probe)
        const hint = unavailable
          ? `${CLIENT_LABEL[target]}：${!probe ? '状态未知' : !probe.installed ? '未安装' : '当前平台不支持切号'}`
          : busy
            ? `${CLIENT_LABEL[target]}：操作进行中，请稍候`
            : active
              ? `点击退出 ${CLIENT_LABEL[target]} 登录`
              : `切换到 ${CLIENT_LABEL[target]}（${status}）`
        const Mark = markFor(target, variant)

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
              disabled={disabled || unavailable || busy}
              onClick={() => (active ? onLogout(target) : onSwitch(target))}
              className={cn(
                'relative grid size-7 place-items-center rounded-lg border transition-colors',
                'disabled:cursor-not-allowed',
                active
                  ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-600 shadow-[0_0_0_1px_rgba(16,185,129,0.12)] dark:border-emerald-400/45 dark:bg-emerald-500/15 dark:text-emerald-300'
                  : 'border-slate-200 bg-white/70 text-slate-500 hover:border-slate-300 hover:text-slate-700 dark:border-slate-800 dark:bg-slate-900/60 dark:text-slate-400 dark:hover:border-slate-700 dark:hover:text-slate-200',
                unavailable && 'opacity-40 hover:border-slate-200 hover:text-slate-500 dark:hover:border-slate-800',
              )}
            >
              {switching ? <IconSpinner className="h-3.5 w-3.5" /> : <Mark size={15} />}
              {active ? (
                <span
                  aria-hidden="true"
                  className="absolute -right-1 -top-1 grid size-3.5 place-items-center rounded-full bg-emerald-500 text-white ring-1 ring-white dark:text-slate-950 dark:ring-slate-900"
                >
                  <IconCheck className="h-2.5 w-2.5" strokeWidth={3} />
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
              {busy
                ? '操作进行中，请稍候'
                : active
                  ? `点击退出 ${CLIENT_LABEL[target]} 登录`
                  : `${CLIENT_LABEL[target]} · ${status}`}
            </span>
          </span>
        )
      })}
    </div>
  )
}
