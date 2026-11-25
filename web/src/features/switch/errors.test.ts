import { describe, expect, it } from 'vitest'
import { ApiError } from '../../lib/api'
import type { Job } from '../../lib/types'
import {
  describeCopyError,
  describeCopyJobError,
  describeSwitchError,
  describeSwitchJobError,
} from './errors'

const job = (error: Job['error']): Job => ({
  id: 'job_1',
  type: 'switch.run',
  status: 'error',
  progress: 40,
  total: 100,
  message: '失败',
  result: {},
  error,
  createdAt: '2026-11-26T00:00:00+08:00',
  updatedAt: '2026-11-26T00:00:01+08:00',
})

describe('describeSwitchError', () => {
  it('409 说明同一时刻只允许一个切号', () => {
    const text = describeSwitchError(new ApiError(409, 'switch_in_progress', '已有切换任务'))
    expect(text).toContain('同一时刻只允许一个切号')
  })

  it('503 指向 sidecar 未运行', () => {
    expect(describeSwitchError(new ApiError(503, 'sidecar_unavailable', 'down'))).toContain(
      'sidecar 未运行',
    )
  })

  it('超时与不支持都有明确文案', () => {
    expect(describeSwitchError(new ApiError(504, 'switch_timeout', 'timeout'))).toContain('切号超时')
    expect(describeSwitchError(new ApiError(501, 'not_supported', 'x'))).toContain('不支持切号')
  })

  it('参数错误原样透出后端 message', () => {
    expect(
      describeSwitchError(new ApiError(422, 'invalid_request', '账号缺少 accessToken，请重新登录后再切号')),
    ).toBe('账号缺少 accessToken，请重新登录后再切号')
  })

  it('未知错误回落到 describeError', () => {
    expect(describeSwitchError(new Error('boom'))).toBe('boom')
  })
})

describe('describeSwitchJobError', () => {
  it('结构化 job.error 走同一套 code 映射', () => {
    const text = describeSwitchJobError(
      job({ code: 'switch_timeout', message: '切号超过 90s 未完成' }),
    )
    expect(text).toContain('切号超时')
  })

  it('纯文本 error 直接展示', () => {
    expect(describeSwitchJobError(job('sidecar 崩溃'))).toBe('sidecar 崩溃')
  })
})

describe('describeCopyError', () => {
  it('复制冲突与超时分别有提示', () => {
    expect(
      describeCopyError(new ApiError(409, 'session_copy_in_progress', 'busy')),
    ).toContain('已有会话复制任务')
    expect(describeCopyError(new ApiError(504, 'session_copy_timeout', 'slow'))).toContain(
      '会话复制超时',
    )
  })

  it('sidecar 不可用提示无法读取会话', () => {
    expect(describeCopyError(new ApiError(503, 'sidecar_unavailable', 'down'))).toContain(
      '无法读取或复制会话',
    )
  })
})

describe('describeCopyJobError', () => {
  it('结构化 job.error 也做 code 映射', () => {
    expect(
      describeCopyJobError({
        ...job({ code: 'session_copy_timeout', message: '超时' }),
        type: 'session.copy',
      }),
    ).toContain('会话复制超时')
  })
})
