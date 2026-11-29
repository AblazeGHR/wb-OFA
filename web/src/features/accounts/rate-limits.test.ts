import { describe, expect, it } from 'vitest'
import type { RateLimitEntry } from '../../lib/types'
import {
  RATE_LIMIT_POLL_MS,
  RATE_LIMIT_STALE_MS,
  activeRateLimits,
  formatRateLimitClock,
  formatRateLimitRemaining,
  normalizeResetAt,
  rateLimitLines,
} from './rate-limits'

const NOW = new Date(2026, 10, 26, 17, 30, 0).getTime()
const MINUTE = 60_000
const HOUR = 60 * MINUTE

function entry(model: string | null, resetAt: number): RateLimitEntry {
  return { model, resetAt }
}

describe('模型限额 · 数据归一化', () => {
  it('秒级时间戳自动换算成毫秒', () => {
    expect(normalizeResetAt(Math.floor((NOW + HOUR) / 1000))).toBeGreaterThan(NOW)
    expect(normalizeResetAt(NOW + HOUR)).toBe(NOW + HOUR)
    expect(normalizeResetAt(0)).toBe(0)
  })

  it('过滤已恢复条目并按 resetAt 升序', () => {
    const entries = [
      entry('slow', NOW + 2 * HOUR),
      entry('gone', NOW - MINUTE),
      entry('soon', NOW + 10 * MINUTE),
    ]

    expect(activeRateLimits(entries, NOW).map((item) => item.model)).toEqual(['soon', 'slow'])
  })
})

describe('模型限额 · 文案', () => {
  it('倒计时保留小时与分钟', () => {
    expect(formatRateLimitRemaining(NOW + 2 * HOUR + 14 * MINUTE, NOW)).toBe('2h14m 后恢复')
    expect(formatRateLimitRemaining(NOW + 8 * MINUTE, NOW)).toBe('8m 后恢复')
    expect(formatRateLimitRemaining(NOW + 2 * HOUR, NOW)).toBe('2h 后恢复')
    expect(formatRateLimitRemaining(NOW - MINUTE, NOW)).toBe('即将恢复')
  })

  it('恢复时刻区分今天/明天/更远', () => {
    expect(formatRateLimitClock(NOW + 2 * HOUR + 14 * MINUTE, NOW)).toBe('19:44')
    expect(formatRateLimitClock(NOW + 24 * HOUR, NOW)).toBe('明天 17:30')
    expect(formatRateLimitClock(NOW + 3 * 24 * HOUR, NOW)).toBe('11/29 17:30')
  })

  it('tooltip 行按恢复时间升序，未知模型不猜测', () => {
    const lines = rateLimitLines(
      [entry('slow', NOW + 2 * HOUR), entry(null, NOW + 5 * MINUTE)],
      NOW,
    )
    expect(lines[0]).toBe('未知模型 · 5m 后恢复（17:35）')
    expect(lines[1]).toBe('slow · 2h 后恢复（19:30）')
  })
})

describe('模型限额 · 恢复时间未知（resetAt=0）', () => {
  it('resetAt=0 保持 0，不折算成 1970 或当前时刻', () => {
    expect(normalizeResetAt(0)).toBe(0)
    expect(formatRateLimitRemaining(0, NOW)).toBe('恢复时间未知')
    expect(formatRateLimitClock(0, NOW)).toBe('等待恢复')
  })

  it('保留未知条目，排在已有时刻的条目之后', () => {
    const entries = [
      entry('unknown', 0),
      entry('slow', NOW + 2 * HOUR),
      entry('soon', NOW + 10 * MINUTE),
    ]

    expect(activeRateLimits(entries, NOW).map((item) => item.model)).toEqual([
      'soon',
      'slow',
      'unknown',
    ])
  })

  it('全部未知时也保留，不因为 <= now 被丢掉', () => {
    const active = activeRateLimits([entry('quota_token_limit', 0)], NOW)
    expect(active).toHaveLength(1)
    expect(activeRateLimits([entry('unknown', 0)], NOW + 30 * 24 * HOUR)).toHaveLength(1)
  })

  it('tooltip 行不编造时刻；正常条目仍带倒计时与时刻', () => {
    const lines = rateLimitLines(
      [entry('quota_token_limit', 0), entry('slow', NOW + 2 * HOUR)],
      NOW,
    )
    expect(lines[0]).toBe('slow · 2h 后恢复（19:30）')
    expect(lines[1]).toBe('quota_token_limit · 恢复时间未知')
  })

  it('正常倒计时文案不回归', () => {
    expect(formatRateLimitRemaining(NOW + 2 * HOUR + 14 * MINUTE, NOW)).toBe('2h14m 后恢复')
    expect(formatRateLimitClock(NOW + 2 * HOUR + 14 * MINUTE, NOW)).toBe('19:44')
  })
})

describe('模型限额 · 轮询配置', () => {
  it('15 秒轮询、10 秒 stale，让 429 后标识更快出现', () => {
    expect(RATE_LIMIT_POLL_MS).toBe(15_000)
    expect(RATE_LIMIT_STALE_MS).toBe(10_000)
  })
})
