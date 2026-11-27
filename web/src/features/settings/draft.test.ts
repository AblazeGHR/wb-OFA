import { describe, expect, it } from 'vitest'
import type { Settings } from '../../lib/types'
import {
  CACHE_TTL_MAX_SEC,
  MAX_TIMES_PER_SCHEDULE,
  addTime,
  cloneSettings,
  diffSettings,
  normalizeTimes,
  parseMinutesInput,
  parseSecondsInput,
  parseTimeInput,
  patchSize,
  removeTime,
  validateSettingsDraft,
} from './draft'

const base: Settings = {
  scheduler: {
    checkin: { enabled: true, times: ['09:00'] },
    keepalive: { enabled: true, times: ['22:00'] },
    active: { enabled: false, times: ['10:00'] },
  },
  credits: { cacheTtlSec: 60, staleSec: 300, autoRefreshMinutes: 0 },
}

describe('parseTimeInput', () => {
  it('接受 HH:MM 与省略分钟的写法，统一补零', () => {
    expect(parseTimeInput('09:30')).toEqual({ ok: true, value: '09:30' })
    expect(parseTimeInput('9:05')).toEqual({ ok: true, value: '09:05' })
    expect(parseTimeInput('9')).toEqual({ ok: true, value: '09:00' })
    expect(parseTimeInput(' 23:59 ')).toEqual({ ok: true, value: '23:59' })
    expect(parseTimeInput('0:00')).toEqual({ ok: true, value: '00:00' })
  })

  it('拒绝越界与非时间格式', () => {
    expect(parseTimeInput('24:00')).toMatchObject({ ok: false, message: '小时需在 0-23 之间' })
    expect(parseTimeInput('09:60')).toMatchObject({ ok: false, message: '分钟需在 0-59 之间' })
    expect(parseTimeInput('9:5:1')).toMatchObject({ ok: false, message: '格式应为 HH:MM（如 09:30）' })
    expect(parseTimeInput('abc')).toMatchObject({ ok: false })
    expect(parseTimeInput('')).toMatchObject({ ok: false, message: '请输入时刻（如 09:30）' })
  })
})

describe('normalizeTimes / addTime / removeTime', () => {
  it('去重升序，丢弃非法格式', () => {
    expect(normalizeTimes(['18:00', '09:00', '09:00', '9:00', '25:00', '10:60'])).toEqual([
      '09:00',
      '18:00',
    ])
  })

  it('添加时自动去重排序', () => {
    expect(addTime(['09:00'], '07:00')).toEqual(['07:00', '09:00'])
    expect(addTime(['09:00'], '09:00')).toEqual(['09:00'])
    expect(addTime(['18:00', '09:00'], '12:30')).toEqual(['09:00', '12:30', '18:00'])
    expect(addTime(['09:00'], '99:00')).toEqual(['09:00'])
  })

  it('移除指定时刻', () => {
    expect(removeTime(['09:00', '18:00'], '09:00')).toEqual(['18:00'])
    expect(removeTime(['09:00'], '12:00')).toEqual(['09:00'])
  })
})

describe('parseSecondsInput', () => {
  it('默认按缓存有效期范围（0-3600）校验', () => {
    expect(parseSecondsInput('300')).toEqual({ ok: true, value: 300 })
    expect(parseSecondsInput('0')).toEqual({ ok: true, value: 0 })
    expect(parseSecondsInput(String(CACHE_TTL_MAX_SEC))).toMatchObject({ ok: true })
  })

  it('拒绝越界与非整数', () => {
    expect(parseSecondsInput('3601')).toMatchObject({ ok: false, message: '不能大于 3600 秒（24 小时）' })
    expect(parseSecondsInput('86401')).toMatchObject({ ok: false })
    expect(parseSecondsInput('300.5')).toMatchObject({ ok: false })
    expect(parseSecondsInput('abc')).toMatchObject({ ok: false })
    expect(parseSecondsInput('')).toMatchObject({ ok: false, message: '请输入秒数' })
  })

  it('过期阈值按 60-86400 单独校验（与后端一致）', () => {
    expect(parseSecondsInput('59', { min: 60, max: 86_400 })).toMatchObject({
      ok: false,
      message: '不能小于 60 秒',
    })
    expect(parseSecondsInput('60', { min: 60, max: 86_400 })).toMatchObject({ ok: true })
  })
})

describe('validateSettingsDraft', () => {
  it('开启但没有时刻要拦住', () => {
    const draft = cloneSettings(base)
    draft.scheduler.checkin = { enabled: true, times: [] }
    expect(validateSettingsDraft(draft)).toEqual(['签到至少需要 1 个时刻'])
  })

  it('后端要求 times 非空：关闭状态下也不允许空数组', () => {
    const draft = cloneSettings(base)
    draft.scheduler.active = { enabled: false, times: [] }
    expect(validateSettingsDraft(draft)).toEqual(['活跃至少需要 1 个时刻'])
  })

  it('超过每组 6 个时刻要拦住', () => {
    const draft = cloneSettings(base)
    draft.scheduler.checkin = {
      enabled: true,
      times: ['01:00', '02:00', '03:00', '04:00', '05:00', '06:00', '07:00'],
    }
    expect(validateSettingsDraft(draft)).toEqual([
      `签到最多 ${MAX_TIMES_PER_SCHEDULE} 个时刻`,
    ])
  })

  it('两段秒数越界要拦住（范围与后端一致：0-3600 / 60-86400）', () => {
    const draft = cloneSettings(base)
    draft.credits = { cacheTtlSec: 3_601, staleSec: 30, autoRefreshMinutes: 0 }
    const problems = validateSettingsDraft(draft)
    expect(problems).toHaveLength(2)
    expect(problems[0]).toContain('缓存有效期')
    expect(problems[1]).toContain('过期阈值')
  })

  it('自动刷新周期越界/小数要拦住', () => {
    const draft = cloneSettings(base)
    draft.credits.autoRefreshMinutes = 1_441
    expect(validateSettingsDraft(draft)[0]).toContain('自动刷新周期')

    draft.credits.autoRefreshMinutes = 1.5
    expect(validateSettingsDraft(draft)[0]).toContain('自动刷新周期')
  })

  it('合法配置没有问题', () => {
    expect(validateSettingsDraft(base)).toEqual([])
  })
})

describe('diffSettings', () => {
  it('没有改动时返回空对象', () => {
    expect(diffSettings(base, cloneSettings(base))).toEqual({})
    expect(patchSize({})).toBe(0)
  })

  it('只提交变化的调度组，组装成 scheduler 段', () => {
    const draft = cloneSettings(base)
    draft.scheduler.checkin = { enabled: true, times: ['18:00', '09:00', '09:00'] }
    expect(diffSettings(base, draft)).toEqual({
      scheduler: { checkin: { enabled: true, times: ['09:00', '18:00'] } },
    })
  })

  it('开关变化时提交完整组对象', () => {
    const draft = cloneSettings(base)
    draft.scheduler.active = { enabled: true, times: ['10:00'] }
    expect(diffSettings(base, draft)).toEqual({
      scheduler: { active: { enabled: true, times: ['10:00'] } },
    })
  })

  it('credits 逐字段比较，只发改动的那个', () => {
    const draft = cloneSettings(base)
    draft.credits.cacheTtlSec = 120
    expect(diffSettings(base, draft)).toEqual({ credits: { cacheTtlSec: 120 } })

    const both = cloneSettings(base)
    both.credits = { cacheTtlSec: 120, staleSec: 600, autoRefreshMinutes: 0 }
    expect(diffSettings(base, both)).toEqual({ credits: { cacheTtlSec: 120, staleSec: 600 } })
  })

  it('自动刷新周期单独变化时只提交该字段', () => {
    const draft = cloneSettings(base)
    draft.credits.autoRefreshMinutes = 30
    expect(diffSettings(base, draft)).toEqual({ credits: { autoRefreshMinutes: 30 } })
    expect(patchSize({ credits: { autoRefreshMinutes: 30 } })).toBe(1)
  })

  it('调度 + 秒数同时改动时两段都带上', () => {
    const draft = cloneSettings(base)
    draft.scheduler.keepalive = { enabled: false, times: ['22:00'] }
    draft.credits.staleSec = 900
    const patch = diffSettings(base, draft)
    expect(patch).toEqual({
      scheduler: { keepalive: { enabled: false, times: ['22:00'] } },
      credits: { staleSec: 900 },
    })
    expect(patchSize(patch)).toBe(2)
  })
})

describe('cloneSettings', () => {
  it('深拷贝，改副本不影响原对象', () => {
    const copy = cloneSettings(base)
    copy.scheduler.checkin.times.push('21:00')
    copy.credits.staleSec = 60
    expect(base.scheduler.checkin.times).toEqual(['09:00'])
    expect(base.credits.staleSec).toBe(300)
  })
})

describe('parseMinutesInput', () => {
  it('接受 0..1440 的整数分钟', () => {
    expect(parseMinutesInput('0')).toEqual({ ok: true, value: 0 })
    expect(parseMinutesInput('30')).toEqual({ ok: true, value: 30 })
    expect(parseMinutesInput(' 1440 ')).toEqual({ ok: true, value: 1_440 })
  })

  it('拒绝越界、小数与空值', () => {
    expect(parseMinutesInput('1441')).toMatchObject({ ok: false })
    expect(parseMinutesInput('1.5')).toMatchObject({ ok: false })
    expect(parseMinutesInput('-30')).toMatchObject({ ok: false })
    expect(parseMinutesInput('')).toMatchObject({ ok: false, message: '请输入分钟数（0 = 关闭）' })
  })
})
