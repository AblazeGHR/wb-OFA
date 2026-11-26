import type { ReactNode } from 'react'
import { isUnauthorized } from '../../lib/api'
import { Button } from '../../app/ui/Button'
import { IconAlert } from '../../app/ui/icons'
import { AdminTokenPrompt } from './AdminTokenPrompt'

export interface ApiErrorBannerProps {
  /** 已格式化的错误文案，例如 “无法加载密钥：…”。 */
  title: ReactNode
  error: unknown
  onRetry: () => void
  testId?: string
  className?: string
}

/**
 * 查询错误的统一横幅：非 401 保持原文案 + 重试；
 * 401 额外展开 AdminTokenPrompt（保存后清空并失效当前查询）。
 */
export function ApiErrorBanner({ title, error, onRetry, testId, className }: ApiErrorBannerProps) {
  return (
    <div
      role="alert"
      data-testid={testId}
      className={
        'rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300 ' +
        (className ?? '')
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="flex items-center gap-2">
          <IconAlert className="h-4 w-4 shrink-0" />
          {title}
        </span>
        <Button size="sm" variant="secondary" onClick={onRetry}>
          重试
        </Button>
      </div>
      {isUnauthorized(error) ? <AdminTokenPrompt onRetried={onRetry} /> : null}
    </div>
  )
}
