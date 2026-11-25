import type { BadgeProps } from '../../app/ui/Badge'
import type { ModelItem } from '../../lib/types'

export const CAPABILITY_LABEL: Record<string, string> = {
  chat: '对话',
  stream: '流式',
  tools: '工具',
  vision: '视觉',
  reasoning: '推理',
  embedding: '向量',
}

export function capabilityLabel(capability: string): string {
  return CAPABILITY_LABEL[capability] ?? capability
}

export const SOURCE_LABEL: Record<string, string> = {
  upstream: '上游探测',
  cache: '缓存',
  static: '静态兜底',
  alias: '别名',
}

export function sourceLabel(source: string): string {
  return SOURCE_LABEL[source] ?? source
}

export function sourceTone(source: string): NonNullable<BadgeProps['tone']> {
  if (source === 'upstream') return 'success'
  if (source === 'static') return 'warning'
  if (source === 'alias') return 'info'
  return 'neutral'
}

/** 上下文窗口：null 显示“未提供”，避免编造数字。 */
export function formatContext(value: number | null | undefined): string {
  if (value === null || value === undefined) return '未提供'
  if (value >= 1024) return `${Math.round(value / 1024)}K`
  return String(value)
}

/** 上游没给倍率时显示“未提供”；有值才展示数字。 */
export function formatMultiplier(value: number | null | undefined): string {
  if (value === null || value === undefined) return '未提供'
  return `${value}×`
}

/** 实测每次请求消耗积分；缺失同样是“未提供”，不按 0 记。 */
export function formatObservedCredits(value: number | null | undefined): string {
  if (value === null || value === undefined) return '未提供'
  return value.toFixed(2).replace(/\.?0+$/, '')
}

export type ModelSort = 'default' | 'credits' | 'context' | 'name'

export const SORT_OPTIONS: Array<{ value: ModelSort; label: string }> = [
  { value: 'default', label: '默认顺序' },
  { value: 'credits', label: '实测积分（高→低）' },
  { value: 'context', label: '上下文（大→小）' },
  { value: 'name', label: '名称' },
]

export function filterAndSortModels(
  models: ModelItem[],
  options: { search: string; capability: string; sort: ModelSort },
): ModelItem[] {
  const keyword = options.search.trim().toLowerCase()
  const filtered = models.filter((model) => {
    if (options.capability && !model.capabilities.includes(options.capability)) return false
    if (!keyword) return true
    return (
      model.id.toLowerCase().includes(keyword) ||
      model.displayName.toLowerCase().includes(keyword)
    )
  })

  const sorted = [...filtered]
  if (options.sort === 'credits') {
    sorted.sort((left, right) => {
      const a = left.observedCreditsPerRequest ?? -1
      const b = right.observedCreditsPerRequest ?? -1
      return b - a || left.id.localeCompare(right.id)
    })
  } else if (options.sort === 'context') {
    sorted.sort((left, right) => (right.contextWindow ?? -1) - (left.contextWindow ?? -1) || left.id.localeCompare(right.id))
  } else if (options.sort === 'name') {
    sorted.sort((left, right) => left.id.localeCompare(right.id))
  }
  return sorted
}

/** 汇总所有出现过的能力，给筛选下拉用。 */
export function collectCapabilities(models: ModelItem[]): string[] {
  const set = new Set<string>()
  for (const model of models) for (const capability of model.capabilities) set.add(capability)
  return [...set].sort()
}
