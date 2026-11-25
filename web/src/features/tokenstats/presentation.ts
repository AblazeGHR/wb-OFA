import type { BadgeProps } from '../../app/ui/Badge'
import type { TokenCounts } from '../../lib/types'

export const TOKEN_SOURCE_LABEL: Record<string, string> = {
  'codebuddy-cli': 'CodeBuddy CLI',
  'workbuddy-cn': 'WorkBuddy 国内版',
  'workbuddy-ai': 'WorkBuddy 国际版',
  ide: 'CodeBuddy IDE',
  vscode: 'VS Code 插件',
}

export function tokenSourceLabel(key: string): string {
  return TOKEN_SOURCE_LABEL[key] ?? key
}

export function formatTokenCount(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(2)}M`
  if (value >= 10_000) return `${Math.round(value / 1000)}K`
  return value.toLocaleString('en-US')
}

/** 缓存命中率：后端 input=0 时给 null。 */
export function formatHitRate(rate: number | null | undefined): string {
  if (rate === null || rate === undefined) return '—'
  return `${Math.round(rate * 1000) / 10}%`
}

export function cacheAgeLabel(ageSec: number | null | undefined): string {
  if (ageSec === null || ageSec === undefined) return '—'
  if (ageSec < 60) return `${ageSec} 秒前`
  const minutes = Math.floor(ageSec / 60)
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.floor(minutes / 60)
  return `${hours} 小时前`
}

export function zeroCounts(): TokenCounts {
  return {
    total: 0,
    input: 0,
    output: 0,
    cacheRead: 0,
    cacheWrite: 0,
    uncachedInput: 0,
    records: 0,
    cacheHitRate: null,
  }
}

export function isEmptyTotals(totals: TokenCounts | undefined): boolean {
  return !totals || totals.total === 0
}

export function sourceTone(supported: boolean): NonNullable<BadgeProps['tone']> {
  return supported ? 'success' : 'neutral'
}

export function scanSummary(lastScan: Record<string, unknown> | null): string {
  if (!lastScan) return '还没有扫描记录'
  const files = Number(lastScan.files ?? lastScan['files'] ?? 0)
  const changed = Number(lastScan.changed ?? 0)
  const duration = Number(lastScan.durationMs ?? 0)
  return `${files} 个文件 · 变更 ${changed} · 耗时 ${duration} ms`
}
