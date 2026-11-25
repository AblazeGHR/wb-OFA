import type { BadgeProps } from '../../app/ui/Badge'
import type { GatewayProtocol, KeyView, RequestLogEntry } from '../../lib/types'

export type KeyStatus = 'active' | 'disabled' | 'expired'

export function keyStatus(key: KeyView): KeyStatus {
  if (key.disabled) return 'disabled'
  if (key.expiresAt && Date.parse(key.expiresAt) <= Date.now()) return 'expired'
  return 'active'
}

export const KEY_STATUS_LABEL: Record<KeyStatus, string> = {
  active: '启用',
  disabled: '已停用',
  expired: '已过期',
}

export function keyStatusTone(status: KeyStatus): NonNullable<BadgeProps['tone']> {
  if (status === 'active') return 'success'
  if (status === 'expired') return 'warning'
  return 'neutral'
}

/** 配额进度：无配额返回 null（表示“不限”）。 */
export function quotaPercent(key: KeyView): number | null {
  if (!key.tokenQuota || key.tokenQuota <= 0) return null
  return Math.max(0, Math.min(100, Math.round((key.tokensUsed / key.tokenQuota) * 100)))
}

export function quotaLabel(key: KeyView): string {
  if (!key.tokenQuota) return '不限'
  return `${key.tokensUsed.toLocaleString('en-US')} / ${key.tokenQuota.toLocaleString('en-US')}`
}

export const PROTOCOL_LABEL: Record<string, string> = {
  chat: 'Chat',
  responses: 'Responses',
  messages: 'Messages',
}

export function statusTone(statusCode: number | null): NonNullable<BadgeProps['tone']> {
  if (statusCode === null) return 'neutral'
  if (statusCode >= 200 && statusCode < 300) return 'success'
  if (statusCode === 429) return 'warning'
  if (statusCode >= 500) return 'danger'
  return 'danger'
}

/** 前置拒绝/上游错误的可读文案；未知码原样展示。 */
export const ERROR_CODE_LABEL: Record<string, string> = {
  invalid_key: '密钥不存在或格式错误',
  key_disabled: '密钥已停用',
  key_expired: '密钥已过期',
  quota_exceeded: 'Token 配额已用尽',
  rate_limited: '请求过于频繁',
  ip_not_allowed: '来源 IP 不在白名单',
  model_not_allowed: '模型不在白名单',
  upstream_timeout: '上游超时',
  upstream_error: '上游返回错误',
  invalid_request: '请求参数非法',
  no_account_available: '没有可用账号',
  unsupported_protocol: '不支持的协议',
}

export function errorCodeLabel(code: string | null): string {
  if (!code) return '—'
  return ERROR_CODE_LABEL[code] ?? code
}

export function logTokens(log: RequestLogEntry): string {
  const prompt = log.promptTokens
  const completion = log.completionTokens
  if (prompt === null && completion === null) return '—'
  return `${prompt ?? 0} / ${completion ?? 0}`
}

export function formatShare(share: number): string {
  return `${Math.round(share * 1000) / 10}%`
}

export function formatMs(value: number | null | undefined): string {
  return typeof value === 'number' ? `${value} ms` : '—'
}

export function formatLatency(p50: number | null, p95: number | null): string {
  if (p50 === null && p95 === null) return '—'
  return `${p50 ?? '—'} / ${p95 ?? '—'} ms`
}

export function formatRate(rate: number): string {
  return `${Math.round(rate * 1000) / 10}%`
}

export function protocolLabel(protocol: GatewayProtocol | string): string {
  return PROTOCOL_LABEL[protocol] ?? protocol
}

/** 密钥是否还能继续用（UI 提示用）。 */
export function keyUsable(key: KeyView): boolean {
  return keyStatus(key) === 'active'
}
