import type { BadgeProps } from '../../app/ui/Badge'
import type { TokenCounts, TokenDailyRow } from '../../lib/types'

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

/** 把多天的 counts 汇总；缓存命中率按汇总后的 input/cacheRead 重算。 */
export function sumTokenCounts(rows: TokenCounts[]): TokenCounts {
  const total = rows.reduce((acc, row) => acc + row.total, 0)
  const input = rows.reduce((acc, row) => acc + row.input, 0)
  const output = rows.reduce((acc, row) => acc + row.output, 0)
  const cacheRead = rows.reduce((acc, row) => acc + row.cacheRead, 0)
  const cacheWrite = rows.reduce((acc, row) => acc + row.cacheWrite, 0)
  const uncachedInput = rows.reduce((acc, row) => acc + row.uncachedInput, 0)
  const records = rows.reduce((acc, row) => acc + row.records, 0)
  return {
    total,
    input,
    output,
    cacheRead,
    cacheWrite,
    uncachedInput,
    records,
    cacheHitRate: input > 0 ? Number((cacheRead / input).toFixed(4)) : null,
  }
}

/** 来源筛选：优先用 daily.bySource，缺失的来源按 0 计。 */
export function aggregateBySource(days: TokenDailyRow[], source: string): TokenCounts {
  return sumTokenCounts(days.map((day) => day.bySource?.[source]).filter(Boolean) as TokenCounts[])
}

/** 模型筛选：优先用 daily.byModel，缺失的模型按 0 计。 */
export function aggregateByModel(days: TokenDailyRow[], model: string): TokenCounts {
  return sumTokenCounts(days.map((day) => day.byModel?.[model]).filter(Boolean) as TokenCounts[])
}
