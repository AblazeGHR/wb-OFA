import type { BadgeProps } from '../../app/ui/Badge'
import type {
  Job,
  SessionCopyItem,
  SessionCopyStatus,
  SessionLinkSuggestion,
  SessionsClient,
} from '../../lib/types'

export const SESSION_CLIENTS: SessionsClient[] = ['workbuddy', 'ide', 'vscode']

export const SESSION_CLIENT_LABEL: Record<SessionsClient, string> = {
  workbuddy: 'WorkBuddy',
  ide: 'CodeBuddy IDE',
  vscode: 'VS Code 插件',
}

export const COPY_STATUS_LABEL: Record<SessionCopyStatus, string> = {
  copied: '已复制',
  already: '已存在',
  error: '失败',
}

export function copyStatusTone(status: SessionCopyStatus): NonNullable<BadgeProps['tone']> {
  if (status === 'copied') return 'success'
  if (status === 'already') return 'info'
  return 'danger'
}

export interface CopyResultView {
  copies: SessionCopyItem[]
  copiedCount: number
  errorCount: number
  linkSuggestion: SessionLinkSuggestion | null
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

/**
 * 从 job.result 里取出会话复制结果。
 *
 * 主服务把 sidecar 的 payload 嵌在 `result.sidecar.result`，并把 `linkSuggestion`
 * 提升到顶层；两处都容忍缺失，避免 sidecar 版本差异导致白屏。
 */
export function readCopyResult(job: Job | null): CopyResultView | null {
  if (!job) return null
  const root = asRecord(job.result)
  if (!root) return null

  const sidecar = asRecord(root.sidecar)
  const inner = sidecar ? asRecord(sidecar.result) : null
  const copiesRaw = inner?.copies
  const copies = Array.isArray(copiesRaw) ? (copiesRaw as SessionCopyItem[]) : []
  const linkRaw = root.linkSuggestion ?? inner?.linkSuggestion
  const linkSuggestion = asRecord(linkRaw) ? (linkRaw as unknown as SessionLinkSuggestion) : null

  if (copies.length === 0 && !linkSuggestion) return null

  const copiedCount =
    typeof inner?.copiedCount === 'number'
      ? inner.copiedCount
      : copies.filter((item) => item.status !== 'error').length
  const errorCount =
    typeof inner?.errorCount === 'number'
      ? inner.errorCount
      : copies.filter((item) => item.status === 'error').length

  return { copies, copiedCount, errorCount, linkSuggestion }
}
