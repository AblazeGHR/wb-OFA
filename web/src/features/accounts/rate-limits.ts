import { useQuery } from '@tanstack/react-query'
import { ApiError, api } from '../../lib/api'
import type { RateLimitEntry, RateLimitsResponse } from '../../lib/types'

export const rateLimitsQueryKey = ['rate-limits'] as const

/** 15 秒轮询 + 10 秒 stale：网关 429 入账后卡片标识尽快出现。 */
export const RATE_LIMIT_POLL_MS = 15_000
export const RATE_LIMIT_STALE_MS = 10_000

export function useRateLimits() {
  return useQuery<RateLimitsResponse>({
    queryKey: rateLimitsQueryKey,
    queryFn: ({ signal }) => api.listRateLimits(signal),
    staleTime: RATE_LIMIT_STALE_MS,
    retry: 0,
    refetchInterval: (query) => {
      // 只在端点不存在/未授权时停止；临时 5xx 继续轮询，否则 chip 会永久空缺
      const error = query.state.error
      if (error instanceof ApiError && (error.status === 404 || error.status === 401)) {
        return false
      }
      return typeof document !== 'undefined' && document.visibilityState === 'hidden'
        ? false
        : RATE_LIMIT_POLL_MS
    },
  })
}

/** 把 `{accounts:[…]}` 转成 `accountId -> limited`，只保留有受限模型的行。 */
export function rateLimitsByAccount(
  response: RateLimitsResponse | undefined,
): Map<string, RateLimitEntry[]> {
  const map = new Map<string, RateLimitEntry[]>()
  for (const account of response?.accounts ?? []) {
    if (account.limited.length > 0) map.set(account.accountId, account.limited)
  }
  return map
}

/**
 * 后端约定毫秒；兼容秒级时间戳，避免把 2026 年算成 1970 年。
 *
 * `0` 是“日志只看到 429、没有官方重置时刻”的哨兵值，必须原样保留 0，
 * 不能被当成 1970 或当前时刻——否则会被判成“已恢复”而整条消失。
 */
export function normalizeResetAt(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return 0
  return value > 1e12 ? value : value * 1000
}

/** 恢复时刻未知（resetAt<=0）：后端已按 TTL 过滤，前端不能自行丢弃。 */
function isUnknownResetAt(resetAt: number): boolean {
  return normalizeResetAt(resetAt) <= 0
}

/**
 * 留下仍是“受限”的条目：已有时刻且未到期，或恢复时刻未知。
 * 排序：已知时刻按升序在前（最早解锁最有行动价值），未知时刻排最后。
 */
export function activeRateLimits(
  entries: RateLimitEntry[] | undefined,
  nowMs: number,
): RateLimitEntry[] {
  const known: RateLimitEntry[] = []
  const unknown: RateLimitEntry[] = []
  for (const entry of entries ?? []) {
    const resetAt = normalizeResetAt(entry.resetAt)
    if (resetAt <= 0) unknown.push(entry)
    else if (resetAt > nowMs) known.push(entry)
  }
  known.sort((left, right) => normalizeResetAt(left.resetAt) - normalizeResetAt(right.resetAt))
  return [...known, ...unknown]
}

/** 倒计时：`2h14m 后恢复`；不足 1 分钟按“即将恢复”。 */
export function formatRateLimitRemaining(resetAt: number, nowMs: number): string {
  const normalized = normalizeResetAt(resetAt)
  if (normalized <= 0) return '恢复时间未知'
  const remainingMs = normalized - nowMs
  if (remainingMs <= 0) return '即将恢复'
  const totalMinutes = Math.max(1, Math.ceil(remainingMs / 60_000))
  const hours = Math.floor(totalMinutes / 60)
  const minutes = totalMinutes % 60
  if (hours > 0 && minutes > 0) return `${hours}h${minutes}m 后恢复`
  if (hours > 0) return `${hours}h 后恢复`
  return `${minutes}m 后恢复`
}

/** 恢复时刻：今天 `17:59`、明天 `明天 09:00`、更远 `9/18 09:00`。 */
export function formatRateLimitClock(resetAt: number, nowMs: number): string {
  const normalized = normalizeResetAt(resetAt)
  if (normalized <= 0) return '等待恢复'
  const reset = new Date(normalized)
  const time = `${String(reset.getHours()).padStart(2, '0')}:${String(reset.getMinutes()).padStart(2, '0')}`
  const midnight = (date: Date) =>
    new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
  const days = Math.round((midnight(reset) - midnight(new Date(nowMs))) / 86_400_000)
  if (days <= 0) return time
  if (days === 1) return `明天 ${time}`
  return `${reset.getMonth() + 1}/${reset.getDate()} ${time}`
}

/**
 * tooltip 行：`模型 · 2h14m 后恢复（17:59）`；归因失败显示“未知模型”；
 * 恢复时刻未知时只写 `模型 · 恢复时间未知`，不编造时刻。
 */
export function rateLimitLines(entries: RateLimitEntry[] | undefined, nowMs: number): string[] {
  return activeRateLimits(entries, nowMs).map((entry) => {
    const model = entry.model?.trim() || '未知模型'
    if (isUnknownResetAt(entry.resetAt)) return `${model} · 恢复时间未知`
    return `${model} · ${formatRateLimitRemaining(entry.resetAt, nowMs)}（${formatRateLimitClock(
      entry.resetAt,
      nowMs,
    )}）`
  })
}
