import { describeError, isUnauthorized } from '../../lib/api'
import { formatUptime } from '../../lib/format'
import { cn } from '../../lib/cn'
import { useServiceHealth } from './useServiceHealth'

type State = 'checking' | 'ok' | 'degraded' | 'offline' | 'unauthorized'

function resolveState(
  status: 'pending' | 'error' | 'success',
  data: { ok: boolean; sidecar: 'down' | 'ready' } | undefined,
): State {
  if (status === 'pending') return 'checking'
  if (status === 'error' || !data) return 'offline'
  if (!data.ok) return 'offline'
  return data.sidecar === 'ready' ? 'ok' : 'degraded'
}

const DOT_CLASSES: Record<State, string> = {
  checking: 'bg-slate-400 animate-pulse',
  ok: 'bg-emerald-500',
  degraded: 'bg-amber-500',
  offline: 'bg-rose-500',
  unauthorized: 'bg-amber-500',
}

const LABEL: Record<State, string> = {
  checking: '连接中',
  ok: '服务正常',
  degraded: '服务正常 · sidecar 未运行',
  offline: '服务未连接',
  unauthorized: '需要管理端 token',
}

/** 顶栏服务状态徽标：一眼看出后端是否可用、sidecar 是否就绪。 */
export function ServiceStatus() {
  const query = useServiceHealth()
  const unauthorized = isUnauthorized(query.error)
  const state = unauthorized
    ? 'unauthorized'
    : resolveState(query.status === 'success' ? 'success' : query.status, query.data)
  const data = query.data
  const detail = unauthorized
    ? 'OFA_ADMIN_TOKEN 已启用：在页面错误提示里填入 token 后重试'
    : state === 'offline'
      ? describeError(query.error) || '无法连接本机服务'
      : data
        ? `v${data.version} · 已运行 ${formatUptime(data.uptimeSec)}`
        : '正在探测 /api/health'

  return (
    <div
      className="flex min-w-0 items-center gap-2"
      title={detail}
      data-testid="service-status"
      data-state={state}
    >
      <span className="relative flex h-2 w-2 shrink-0">
        <span className={cn('h-2 w-2 rounded-full', DOT_CLASSES[state])} />
      </span>
      <span
        className={cn(
          'truncate text-xs font-medium',
          state === 'offline'
            ? 'text-rose-600 dark:text-rose-400'
            : state === 'degraded' || state === 'unauthorized'
              ? 'text-amber-600 dark:text-amber-400'
              : 'text-slate-600 dark:text-slate-300',
        )}
      >
        {LABEL[state]}
      </span>
      <span className="hidden truncate text-xs text-slate-400 sm:inline dark:text-slate-500">
        {detail}
      </span>
    </div>
  )
}
