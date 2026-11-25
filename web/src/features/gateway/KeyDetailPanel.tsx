import { lazy, Suspense, useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { describeError } from '../../lib/api'
import { formatDateTime } from '../../lib/format'
import { Button } from '../../app/ui/Button'
import { Skeleton } from '../../app/ui/Skeleton'
import { IconAlert, IconClose } from '../../app/ui/icons'
import { useKeyUsage } from './queries'
import { formatShare } from './presentation'

const TrendChart = lazy(() => import('./charts/TrendChart'))

const DAY_OPTIONS = [7, 30, 90] as const

export interface KeyDetailPanelProps {
  open: boolean
  onClose: () => void
  keyId: string | null
  keyName: string
}

/** 密钥详情抽屉：用量台账（totals/lifetime/daily 图/top 模型/IP），不含明文。 */
export function KeyDetailPanel({ open, onClose, keyId, keyName }: KeyDetailPanelProps) {
  const [days, setDays] = useState<number>(30)
  const query = useKeyUsage(open ? keyId : null, days)

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open, onClose])

  if (!open) return null
  const usage = query.data ?? null
  const points = (usage?.daily ?? []).map((point) => ({
    label: point.day.slice(5),
    requests: point.requests,
    tokens: point.tokens,
  }))

  return createPortal(
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-slate-950/40 backdrop-blur-[1px]" onClick={onClose} aria-hidden="true" />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="密钥详情"
        data-testid="key-detail"
        className="relative flex h-full w-full max-w-lg flex-col border-l border-slate-200 bg-white shadow-2xl dark:border-slate-800 dark:bg-slate-900"
      >
        <header className="flex items-start justify-between gap-3 border-b border-slate-100 px-5 py-4 dark:border-slate-800">
          <div className="min-w-0">
            <h2 className="truncate text-base font-semibold text-slate-900 dark:text-slate-100">{keyName}</h2>
            <p className="mt-0.5 truncate font-mono text-[11px] text-slate-400 dark:text-slate-500">{keyId}</p>
          </div>
          <Button variant="ghost" size="sm" aria-label="关闭详情" onClick={onClose} data-testid="key-detail-close">
            <IconClose />
          </Button>
        </header>

        <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
          {query.isPending ? (
            <div className="space-y-2" aria-busy="true">
              <Skeleton className="h-16 w-full rounded-xl" />
              <Skeleton className="h-32 w-full rounded-xl" />
            </div>
          ) : null}

          {query.isError ? (
            <p role="alert" className="flex items-center gap-2 text-sm text-rose-600 dark:text-rose-400">
              <IconAlert className="h-4 w-4" />
              {describeError(query.error)}
            </p>
          ) : null}

          {usage ? (
            <>
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs text-slate-500 dark:text-slate-400">
                  {usage.from} → {usage.to}
                </span>
                <div className="flex items-center gap-1" role="group" aria-label="统计窗口">
                  {DAY_OPTIONS.map((option) => (
                    <button
                      key={option}
                      type="button"
                      onClick={() => setDays(option)}
                      aria-pressed={days === option}
                      data-testid={`key-days-${option}`}
                      className={
                        days === option
                          ? 'rounded-md bg-indigo-600 px-2 py-0.5 text-[11px] text-white'
                          : 'rounded-md px-2 py-0.5 text-[11px] text-slate-500 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800'
                      }
                    >
                      {option} 天
                    </button>
                  ))}
                </div>
              </div>

              <div className="grid grid-cols-3 gap-2 text-center">
                {[
                  { label: '窗口请求', value: usage.totals.requests.toLocaleString('en-US') },
                  { label: '窗口 Tokens', value: usage.totals.tokens.toLocaleString('en-US') },
                  { label: '窗口积分', value: usage.totals.credits.toLocaleString('en-US') },
                ].map((item) => (
                  <div
                    key={item.label}
                    className="rounded-xl border border-slate-200 px-2 py-2 dark:border-slate-800"
                  >
                    <div className="text-sm font-semibold tabular-nums text-slate-900 dark:text-slate-100">
                      {item.value}
                    </div>
                    <div className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">{item.label}</div>
                  </div>
                ))}
              </div>

              <p className="text-[11px] text-slate-500 dark:text-slate-400">
                全量累计：{usage.lifetime.requests.toLocaleString('en-US')} 次请求 ·{' '}
                {usage.lifetime.tokens.toLocaleString('en-US')} tokens ·{' '}
                {usage.lifetime.credits.toLocaleString('en-US')} 积分
              </p>

              <section>
                <h3 className="text-xs font-medium text-slate-500 dark:text-slate-400">每日用量</h3>
                <Suspense fallback={<Skeleton className="mt-2 h-32 w-full rounded-xl" />}>
                  <TrendChart points={points} height={150} className="mt-2" />
                </Suspense>
              </section>

              <section>
                <h3 className="text-xs font-medium text-slate-500 dark:text-slate-400">Top 模型</h3>
                {usage.topModels.length === 0 ? (
                  <p className="mt-1 text-[11px] text-slate-400 dark:text-slate-500">还没有模型用量</p>
                ) : (
                  <ul className="mt-1 space-y-1 text-[11px]">
                    {usage.topModels.map((model) => (
                      <li key={model.model} className="flex items-center justify-between gap-2">
                        <span className="min-w-0 truncate text-slate-600 dark:text-slate-300">{model.model}</span>
                        <span className="shrink-0 tabular-nums text-slate-400 dark:text-slate-500">
                          {model.requests} 次 · {formatShare(model.share)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section>
                <h3 className="text-xs font-medium text-slate-500 dark:text-slate-400">
                  最近来源 IP（{usage.ips.length}）
                </h3>
                {usage.ips.length === 0 ? (
                  <p className="mt-1 text-[11px] text-slate-400 dark:text-slate-500">还没有记录到来源 IP</p>
                ) : (
                  <ul className="mt-1 space-y-1 font-mono text-[11px] text-slate-600 dark:text-slate-300">
                    {usage.ips.map((ip) => (
                      <li key={ip.ip} className="flex items-center justify-between gap-2">
                        <span className="truncate">{ip.ip}</span>
                        <span className="shrink-0 text-slate-400 dark:text-slate-500">
                          {formatDateTime(ip.lastSeen)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </>
          ) : null}
        </div>
      </aside>
    </div>,
    document.body,
  )
}
