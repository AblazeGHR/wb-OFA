import type { AccountStatus, Credits, Job, LoginFlowStatus, Variant } from './types'

const PLACEHOLDER = '—'

/** 千分位整数；null 用占位符，避免 UI 出现 NaN。 */
export function formatInt(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return PLACEHOLDER
  const sign = value < 0 ? '-' : ''
  const digits = Math.abs(Math.trunc(value)).toString()
  return sign + digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
}

/** `1,234 / 2,000`；缺失时退化为可用的一半。 */
export function formatCredits(credits: Credits | null): string {
  if (!credits) return PLACEHOLDER
  const remaining = formatInt(credits.remaining)
  if (credits.capacity === null || credits.capacity === undefined) return remaining
  return `${remaining} / ${formatInt(credits.capacity)}`
}

/** 积分数值：保留最多 2 位小数，带千分位（积分包可能是 661.61）。 */
export function formatCreditAmount(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return PLACEHOLDER
  return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(value)
}

/** 时刻：`HH:MM`，用于“数据时间”。 */
export function formatClock(iso: string | null | undefined): string {
  const date = toDate(iso)
  if (!date) return PLACEHOLDER
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/** 积分百分比，用于进度条宽度；数据不全时返回 0。 */
export function creditsPercent(credits: Credits | null): number {
  if (!credits || credits.remaining === null || !credits.capacity) return 0
  const ratio = (credits.remaining / credits.capacity) * 100
  if (!Number.isFinite(ratio)) return 0
  return Math.max(0, Math.min(100, ratio))
}

function pad(value: number): string {
  return value.toString().padStart(2, '0')
}

function toDate(iso: string | null | undefined): Date | null {
  if (!iso) return null
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? null : date
}

/** `MM-DD HH:mm`（本地时区），用于绝对时间列。 */
export function formatDateTime(iso: string | null | undefined): string {
  const date = toDate(iso)
  if (!date) return PLACEHOLDER
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/** `YYYY-MM-DD HH:mm`，用于到期等需要年份的场景。 */
export function formatFullDateTime(iso: string | null | undefined): string {
  const date = toDate(iso)
  if (!date) return PLACEHOLDER
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/**
 * 相对时间：`12 秒前` / `3 分钟前` / `2 小时前` / `5 天前`。
 * `nowMs` 由调用方传入（共享时钟），保证列表内所有行同一时刻。
 */
export function formatRelative(iso: string | null | undefined, nowMs: number): string {
  const date = toDate(iso)
  if (!date) return PLACEHOLDER
  const diffSec = Math.floor((nowMs - date.getTime()) / 1000)
  if (diffSec < 0) return '刚刚'
  if (diffSec < 5) return '刚刚'
  if (diffSec < 60) return `${diffSec} 秒前`
  const diffMin = Math.floor(diffSec / 60)
  if (diffMin < 60) return `${diffMin} 分钟前`
  const diffHour = Math.floor(diffMin / 60)
  if (diffHour < 24) return `${diffHour} 小时前`
  const diffDay = Math.floor(diffHour / 24)
  if (diffDay < 30) return `${diffDay} 天前`
  const diffMonth = Math.floor(diffDay / 30)
  if (diffMonth < 12) return `${diffMonth} 个月前`
  return `${Math.floor(diffMonth / 12)} 年前`
}

/**
 * 积分数据的“数据时间”文案。
 *
 * 约定：`stale=true` 时先说“已过期”，再补充相对时间；从未查询返回“未查询”。
 */
export function formatCreditsAge(credits: Credits | null, nowMs: number): string {
  if (!credits) return '未查询'
  const relative = credits.updatedAt ? formatRelative(credits.updatedAt, nowMs) : null
  // 后端失败时保留旧值、只写 credits_error；从未成功过时 updatedAt 为 null
  if (credits.error) return relative ? `更新失败 · ${relative}` : '更新失败'
  if (!relative) return credits.stale ? '已过期' : '未查询'
  if (credits.stale) return `已过期 · ${relative}`
  return relative
}

/** 二维码剩余有效时间：`4:32`，已过期返回 `0:00`。 */
export function formatCountdown(expiresAt: string | null | undefined, nowMs: number): string {
  const date = toDate(expiresAt)
  if (!date) return '0:00'
  const remainSec = Math.max(0, Math.floor((date.getTime() - nowMs) / 1000))
  return `${Math.floor(remainSec / 60)}:${pad(remainSec % 60)}`
}

export function isExpiredAt(expiresAt: string | null | undefined, nowMs: number): boolean {
  const date = toDate(expiresAt)
  if (!date) return false
  return date.getTime() <= nowMs
}

/** 字节数：`1.2 MB`。 */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return PLACEHOLDER
  if (bytes < 1024) return `${Math.round(bytes)} B`
  const units = ['KB', 'MB', 'GB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value.toFixed(value >= 10 ? 0 : 1)} ${units[unit]}`
}

/** epoch 毫秒 → 相对时间（会话列表用）。 */
export function formatEpochRelative(epochMs: number | null | undefined, nowMs: number): string {
  if (epochMs === null || epochMs === undefined || !Number.isFinite(epochMs)) return PLACEHOLDER
  return formatRelative(new Date(epochMs).toISOString(), nowMs)
}

/** 服务运行时长：`3 小时 12 分`。 */
export function formatUptime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return PLACEHOLDER
  const total = Math.floor(seconds)
  if (total < 60) return `${total} 秒`
  const minutes = Math.floor(total / 60)
  if (minutes < 60) return `${minutes} 分钟`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小时 ${minutes % 60} 分`
  return `${Math.floor(hours / 24)} 天 ${hours % 24} 小时`
}

export function variantLabel(variant: Variant): string {
  return variant === 'cn' ? '国内版' : '国际版'
}

export function statusLabel(status: AccountStatus): string {
  switch (status) {
    case 'active':
      return '正常'
    case 'expired':
      return '已过期'
    case 'need_relogin':
      return '需重新登录'
    case 'disabled':
      return '已禁用'
    default:
      return status
  }
}

export function flowStatusLabel(status: LoginFlowStatus): string {
  switch (status) {
    case 'pending':
      return '等待扫码'
    case 'scanned':
      return '已扫码，待确认'
    case 'confirmed':
      return '已确认'
    case 'expired':
      return '二维码已过期'
    case 'error':
      return '登录失败'
    case 'cancelled':
      return '已取消'
    default:
      return status
  }
}

/** 任务进度文案：计数任务 `2 / 3`，切号/会话复制按百分比。 */
export function formatJobProgress(job: Job): string {
  const total = job.total > 0 ? job.total : 0
  if (job.type === 'switch.run' || job.type === 'session.copy') {
    const percent = total > 0 ? Math.min(100, Math.round((job.progress / total) * 100)) : 0
    return `${percent}%`
  }
  return total > 0 ? `${Math.min(job.progress, total)} / ${total}` : `${job.progress}`
}

/** 任务完成文案：total=0（无事可做）时不说 0/0。 */
export function formatJobDone(job: Job, label: string): string {
  if (job.total <= 0) return `${label}（没有需要处理的账号）`
  return `${label}（${formatJobProgress(job)}）`
}

/** 任务错误文案；兼容结构化 error 与纯文本。 */
export function jobErrorMessage(job: Job): string {
  if (!job.error) return job.message || '任务失败'
  if (typeof job.error === 'string') return job.error
  return job.error.message || job.error.code
}

export function isTerminalJobStatus(status: Job['status']): boolean {
  return status === 'done' || status === 'error' || status === 'cancelled'
}

export function isTerminalFlowStatus(status: LoginFlowStatus): boolean {
  return (
    status === 'confirmed' || status === 'expired' || status === 'error' || status === 'cancelled'
  )
}
