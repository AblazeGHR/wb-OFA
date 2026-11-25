import { describe, expect, it } from 'vitest'
import {
  creditsPercent,
  formatCountdown,
  formatCredits,
  formatCreditsAge,
  formatDateTime,
  formatInt,
  formatJobDone,
  formatJobProgress,
  formatRelative,
  formatUptime,
  isExpiredAt,
  isTerminalFlowStatus,
  isTerminalJobStatus,
  jobErrorMessage,
  statusLabel,
  variantLabel,
} from './format'
import type { Credits, Job } from './types'

const NOW = new Date('2026-11-25T22:00:00+08:00').getTime()

function credits(overrides: Partial<Credits> = {}): Credits {
  return {
    remaining: 1234,
    capacity: 2000,
    soonestExpireAt: '2026-11-28T22:00:00+08:00',
    updatedAt: '2026-11-25T21:59:48+08:00',
    stale: false,
    error: null,
    ...overrides,
  }
}

describe('formatInt / formatCredits', () => {
  it('加千分位', () => {
    expect(formatInt(1234)).toBe('1,234')
    expect(formatInt(0)).toBe('0')
    expect(formatInt(1234567)).toBe('1,234,567')
    expect(formatInt(-1234)).toBe('-1,234')
  })

  it('缺失值用占位符而不是 NaN', () => {
    expect(formatInt(null)).toBe('—')
    expect(formatInt(undefined)).toBe('—')
    expect(formatCredits(null)).toBe('—')
  })

  it('输出剩余/总额', () => {
    expect(formatCredits(credits())).toBe('1,234 / 2,000')
    expect(formatCredits(credits({ capacity: null }))).toBe('1,234')
  })
})

describe('creditsPercent', () => {
  it('按比例计算并夹在 0-100', () => {
    expect(creditsPercent(credits())).toBeCloseTo(61.7, 1)
    expect(creditsPercent(credits({ remaining: 9999 }))).toBe(100)
    expect(creditsPercent(credits({ remaining: -10 }))).toBe(0)
  })

  it('数据不全时为 0', () => {
    expect(creditsPercent(null)).toBe(0)
    expect(creditsPercent(credits({ capacity: null }))).toBe(0)
    expect(creditsPercent(credits({ remaining: null }))).toBe(0)
  })
})

describe('formatRelative', () => {
  it('按秒/分/小时/天分档', () => {
    expect(formatRelative(new Date(NOW - 12_000).toISOString(), NOW)).toBe('12 秒前')
    expect(formatRelative(new Date(NOW - 90_000).toISOString(), NOW)).toBe('1 分钟前')
    expect(formatRelative(new Date(NOW - 3 * 3_600_000).toISOString(), NOW)).toBe('3 小时前')
    expect(formatRelative(new Date(NOW - 2 * 86_400_000).toISOString(), NOW)).toBe('2 天前')
  })

  it('未来时间显示刚刚，空值显示占位符', () => {
    expect(formatRelative(new Date(NOW + 5_000).toISOString(), NOW)).toBe('刚刚')
    expect(formatRelative(null, NOW)).toBe('—')
    expect(formatRelative('not-a-date', NOW)).toBe('—')
  })
})

describe('formatCreditsAge', () => {
  it('新鲜数据显示相对时间', () => {
    expect(formatCreditsAge(credits(), NOW)).toBe('12 秒前')
  })

  it('stale 数据先说已过期', () => {
    expect(
      formatCreditsAge(credits({ stale: true, updatedAt: new Date(NOW - 90_000).toISOString() }), NOW),
    ).toBe('已过期 · 1 分钟前')
  })

  it('刷新失败也要能看出时间', () => {
    expect(formatCreditsAge(credits({ error: 'upstream_timeout' }), NOW)).toBe('更新失败 · 12 秒前')
  })

  it('从未成功且带错误时显示更新失败', () => {
    expect(
      formatCreditsAge(credits({ error: 'missing_token', updatedAt: null, stale: true }), NOW),
    ).toBe('更新失败')
  })

  it('从未查询', () => {
    expect(formatCreditsAge(null, NOW)).toBe('未查询')
    expect(formatCreditsAge(credits({ updatedAt: null }), NOW)).toBe('未查询')
    expect(formatCreditsAge(credits({ updatedAt: null, stale: true }), NOW)).toBe('已过期')
  })
})

describe('时间格式', () => {
  it('formatDateTime 输出 MM-DD HH:mm', () => {
    // 用本地时间构造，避免测试机时区不同导致断言漂移
    const local = new Date(2026, 10, 25, 21, 59)
    expect(formatDateTime(local.toISOString())).toBe('11-25 21:59')
    expect(formatDateTime(null)).toBe('—')
  })

  it('formatCountdown 输出分:秒并夹到 0', () => {
    expect(formatCountdown(new Date(NOW + 65_000).toISOString(), NOW)).toBe('1:05')
    expect(formatCountdown(new Date(NOW - 1_000).toISOString(), NOW)).toBe('0:00')
    expect(formatCountdown(null, NOW)).toBe('0:00')
  })

  it('isExpiredAt 判断二维码有效期', () => {
    expect(isExpiredAt(new Date(NOW - 1).toISOString(), NOW)).toBe(true)
    expect(isExpiredAt(new Date(NOW + 1_000).toISOString(), NOW)).toBe(false)
    expect(isExpiredAt(null, NOW)).toBe(false)
  })

  it('formatUptime 输出可读时长', () => {
    expect(formatUptime(12)).toBe('12 秒')
    expect(formatUptime(1_200)).toBe('20 分钟')
    expect(formatUptime(3_725)).toBe('1 小时 2 分')
    expect(formatUptime(90_000)).toBe('1 天 1 小时')
  })
})

describe('状态与任务文案', () => {
  it('variant / status 标签', () => {
    expect(variantLabel('cn')).toBe('国内版')
    expect(variantLabel('ai')).toBe('国际版')
    expect(statusLabel('active')).toBe('正常')
    expect(statusLabel('need_relogin')).toBe('需重新登录')
    expect(statusLabel('disabled')).toBe('已禁用')
  })

  it('任务进度与错误文案兼容结构化/纯文本', () => {
    const job: Job = {
      id: 'job_1',
      type: 'credits.refresh',
      status: 'running',
      progress: 2,
      total: 3,
      message: '',
      result: {},
      error: null,
      createdAt: '2026-11-25T22:00:00+08:00',
      updatedAt: '2026-11-25T22:00:01+08:00',
    }
    expect(formatJobProgress(job)).toBe('2 / 3')
    expect(formatJobDone(job, '签到完成')).toBe('签到完成（2 / 3）')
    expect(formatJobDone({ ...job, total: 0, progress: 0 }, '签到完成')).toBe(
      '签到完成（没有需要处理的账号）',
    )
    // 切号/会话复制按百分比展示
    expect(formatJobProgress({ ...job, type: 'switch.run', progress: 50, total: 100 })).toBe('50%')
    expect(formatJobDone({ ...job, type: 'session.copy', progress: 100, total: 100 }, '复制完成')).toBe(
      '复制完成（100%）',
    )
    expect(jobErrorMessage({ ...job, error: { code: 'upstream_timeout', message: '上游超时' } })).toBe(
      '上游超时',
    )
    expect(jobErrorMessage({ ...job, error: '整批失败' })).toBe('整批失败')
    expect(jobErrorMessage({ ...job, message: '进行中' })).toBe('进行中')
  })

  it('终态判断', () => {
    expect(isTerminalJobStatus('done')).toBe(true)
    expect(isTerminalJobStatus('running')).toBe(false)
    expect(isTerminalFlowStatus('confirmed')).toBe(true)
    expect(isTerminalFlowStatus('scanned')).toBe(false)
  })
})
