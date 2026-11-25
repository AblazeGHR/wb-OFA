import { ApiError, describeError } from '../../lib/api'
import { jobErrorMessage } from '../../lib/format'
import type { Job } from '../../lib/types'

function codeOf(error: unknown): string | null {
  return error instanceof ApiError ? error.code : null
}

/** 切号失败文案：409 / 503 / 超时 / 不支持都给出可执行提示。 */
export function describeSwitchError(error: unknown): string {
  const code = codeOf(error)
  switch (code) {
    case 'switch_in_progress':
      return '已有切换任务在执行，请等它结束再试（同一时刻只允许一个切号）'
    case 'sidecar_unavailable':
      return 'sidecar 未运行：无法切号。确认 ofa-sidecar 已启动后点重试'
    case 'switch_timeout':
      return '切号超时：客户端可能正被占用，关闭客户端后重试'
    case 'not_supported':
      return '当前平台或该客户端不支持切号'
    case 'account_not_found':
      return '账号不存在或已被删除'
    case 'unauthorized':
      return '需要管理端 token：在错误提示里填入后重试'
    case 'invalid_request':
      return error instanceof ApiError && error.message ? error.message : '切号参数不合法'
    default:
      return describeError(error)
  }
}

/** 任务终态错误的文案（job.error 可能是结构化 error 或纯文本）。 */
export function describeSwitchJobError(job: Job): string {
  const error = job.error
  if (error && typeof error === 'object') {
    return describeSwitchError(new ApiError(0, error.code, error.message))
  }
  return jobErrorMessage(job)
}

/** 会话复制失败文案。 */
export function describeCopyError(error: unknown): string {
  const code = codeOf(error)
  switch (code) {
    case 'session_copy_in_progress':
      return '已有会话复制任务在执行，请稍后重试'
    case 'session_copy_timeout':
      return '会话复制超时：客户端可能被占用，关闭后重试'
    case 'sidecar_unavailable':
      return 'sidecar 未运行：无法读取或复制会话'
    case 'invalid_request':
      return error instanceof ApiError && error.message ? error.message : '复制参数不合法'
    case 'account_not_found':
      return '账号不存在或已被删除'
    default:
      return describeError(error)
  }
}

export function describeCopyJobError(job: Job): string {
  const error = job.error
  if (error && typeof error === 'object') {
    return describeCopyError(new ApiError(0, error.code, error.message))
  }
  return jobErrorMessage(job)
}
