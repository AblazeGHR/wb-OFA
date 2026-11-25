import { describe, expect, it } from 'vitest'
import type { CreditPackage } from '../../lib/types'
import { packageExpiryState } from './presentation'

const NOW = new Date(2026, 10, 26, 12, 0, 0).getTime()
const DAY = 86_400_000

function pkg(overrides: Partial<CreditPackage> = {}): CreditPackage {
  return {
    remaining: 10,
    capacity: 100,
    expireAt: null,
    label: '积分包',
    ...overrides,
  }
}

describe('积分包状态 · 非字符串 status 兼容', () => {
  it('status=0 不崩溃，按 expireAt 推导为正常', () => {
    const state = packageExpiryState(
      pkg({ status: 0, expireAt: new Date(NOW + 30 * DAY).toISOString() }),
      NOW,
    )
    expect(state).toBe('active')
  })

  it('status=3 不被误判为 expired，仍按 expireAt 推导', () => {
    expect(
      packageExpiryState(
        pkg({ status: 3, expireAt: new Date(NOW + 30 * DAY).toISOString() }),
        NOW,
      ),
    ).toBe('active')
    expect(
      packageExpiryState(pkg({ status: 3, expireAt: new Date(NOW - DAY).toISOString() }), NOW),
    ).toBe('expired')
  })

  it('数字字符串 status="0"/"3" 同样不参与枚举判定', () => {
    expect(
      packageExpiryState(
        pkg({ status: '0', expireAt: new Date(NOW + 5 * DAY).toISOString() }),
        NOW,
      ),
    ).toBe('expiring')
    expect(
      packageExpiryState(pkg({ status: '3', expireAt: new Date(NOW - DAY).toISOString() }), NOW),
    ).toBe('expired')
  })
})

describe('积分包状态 · 字符串枚举', () => {
  it('status="expired" 优先于未来的 expireAt', () => {
    expect(
      packageExpiryState(
        pkg({ status: 'expired', expireAt: new Date(NOW + 30 * DAY).toISOString() }),
        NOW,
      ),
    ).toBe('expired')
  })

  it('status 大小写不敏感，expiring/expiring_soon 都识别', () => {
    expect(packageExpiryState(pkg({ status: 'EXPIRING' }), NOW)).toBe('expiring')
    expect(packageExpiryState(pkg({ status: 'Expiring_Soon' }), NOW)).toBe('expiring')
  })

  it('status=null 完全按 7 天窗口从 expireAt 推导', () => {
    expect(
      packageExpiryState(pkg({ status: null, expireAt: new Date(NOW + 5 * DAY).toISOString() }), NOW),
    ).toBe('expiring')
    expect(
      packageExpiryState(pkg({ status: null, expireAt: new Date(NOW + 30 * DAY).toISOString() }), NOW),
    ).toBe('active')
    expect(
      packageExpiryState(pkg({ status: null, expireAt: new Date(NOW - DAY).toISOString() }), NOW),
    ).toBe('expired')
    expect(packageExpiryState(pkg({ status: null, expireAt: null }), NOW)).toBe('active')
  })
})
