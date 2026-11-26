import { describe, expect, it } from 'vitest'
import type { TokenCounts, TokenDailyRow } from '../../lib/types'
import { aggregateByModel, aggregateBySource, sumTokenCounts } from './presentation'

function counts(total: number, records: number): TokenCounts {
  return {
    total,
    input: Math.round(total * 0.7),
    output: total - Math.round(total * 0.7),
    cacheRead: 40,
    cacheWrite: 5,
    uncachedInput: 20,
    records,
    cacheHitRate: 0.5,
  }
}

function day(date: string, total: number): TokenDailyRow {
  return {
    date,
    ...counts(total, 3),
    bySource: {
      'codebuddy-cli': counts(total, 2),
      'workbuddy-cn': counts(10, 1),
    },
    byModel: {
      'claude-sonnet-4': counts(total, 2),
      'gpt-5-codex': counts(5, 1),
    },
  }
}

describe('Token 统计 · 前端聚合', () => {
  it('sumTokenCounts 汇总各项并重算缓存命中率', () => {
    const result = sumTokenCounts([counts(100, 2), counts(300, 5)])

    expect(result.total).toBe(400)
    expect(result.records).toBe(7)
    expect(result.input).toBe(280)
    expect(result.output).toBe(120)
    expect(result.cacheRead).toBe(80)
    expect(result.cacheHitRate).toBeCloseTo(80 / 280, 4)
  })

  it('aggregateBySource 只累加所选来源', () => {
    const result = aggregateBySource([day('2026-11-25', 100), day('2026-11-26', 50)], 'workbuddy-cn')

    expect(result.total).toBe(20)
    expect(result.records).toBe(2)
  })

  it('aggregateByModel 只累加所选模型，缺失时返回 0', () => {
    expect(
      aggregateByModel([day('2026-11-25', 100), day('2026-11-26', 50)], 'claude-sonnet-4').total,
    ).toBe(150)
    expect(aggregateByModel([day('2026-11-25', 100)], 'missing-model').total).toBe(0)
  })
})
