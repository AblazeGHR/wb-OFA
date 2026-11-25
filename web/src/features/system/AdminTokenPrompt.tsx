import { useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { setAdminToken } from '../../lib/api'
import { Button } from '../../app/ui/Button'

/**
 * 401 时的管理端 token 兜底入口。
 *
 * 后端设置 `OFA_ADMIN_TOKEN` 后所有 `/api/*` 都要求 Bearer；token 只写进本机
 * localStorage（`ofa.adminToken`），输入框是 password，界面上不回显任何值。
 */
export function AdminTokenPrompt({ onRetried }: { onRetried?: () => void }) {
  const queryClient = useQueryClient()
  const [token, setToken] = useState('')
  const [saved, setSaved] = useState(false)

  const retry = () => {
    void queryClient.invalidateQueries()
    onRetried?.()
  }

  const save = () => {
    const value = token.trim()
    if (!value) return
    setAdminToken(value)
    setToken('')
    setSaved(true)
    retry()
  }

  return (
    <div data-testid="admin-token-prompt" className="mt-2 space-y-2">
      <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-300">
        需要管理端 token（HTTP 401）：填入服务端 <code>OFA_ADMIN_TOKEN</code> 的值后重试。
        token 只保存在本标签页的 sessionStorage（关闭标签页即失效），不会回显到界面。
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <input
          type="password"
          value={token}
          onChange={(event) => setToken(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') {
              event.preventDefault()
              save()
            }
          }}
          aria-label="管理端 token"
          placeholder="Bearer token（仅本标签页有效）"
          autoComplete="off"
          data-testid="admin-token-input"
          className="h-8 w-56 rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-400 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder:text-slate-500"
        />
        <Button
          size="sm"
          variant="primary"
          onClick={save}
          disabled={token.trim().length === 0}
          data-testid="admin-token-save"
        >
          保存并重试
        </Button>
        {saved ? (
          <Button size="sm" variant="secondary" onClick={retry} data-testid="admin-token-retry">
            重试
          </Button>
        ) : null}
      </div>
    </div>
  )
}
