import { useEffect, useState } from 'react'
import { Dialog } from '../../app/ui/Dialog'
import { Button } from '../../app/ui/Button'
import { IconAlert, IconCopy } from '../../app/ui/icons'

export interface KeySecretDialogProps {
  open: boolean
  /** 一次性明文；关闭后调用方应丢弃。 */
  secret: string | null
  keyName: string
  mode: 'create' | 'rotate'
  onClose: () => void
}

/**
 * 一次性密钥展示：只显示一次，提供复制与明确警告。
 * 明文不写入任何持久化，关闭即丢弃。
 */
export function KeySecretDialog({ open, secret, keyName, mode, onClose }: KeySecretDialogProps) {
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    if (open) setCopied(false)
  }, [open, secret])

  const copy = async () => {
    if (!secret) return
    try {
      await navigator.clipboard.writeText(secret)
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={mode === 'create' ? '密钥已创建' : '密钥已轮换'}
      description="明文只在此处显示一次，关闭后无法再次查看。"
      dismissible={false}
      footer={
        <Button variant="primary" onClick={onClose} data-testid="secret-ack">
          我已保存，关闭
        </Button>
      }
    >
      <div className="space-y-3">
        <p className="text-xs text-slate-500 dark:text-slate-400">
          {keyName} · {mode === 'create' ? '新建' : '轮换后旧明文已立即失效'}
        </p>
        <div className="flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200">
          <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
          <span>这是唯一一次展示；离开本页后将无法找回，只能重新轮换。</span>
        </div>
        <div className="flex items-center gap-2">
          <code
            data-testid="key-secret"
            className="min-w-0 flex-1 break-all rounded-lg bg-slate-100 px-3 py-2 font-mono text-xs text-slate-800 dark:bg-slate-800 dark:text-slate-100"
          >
            {secret}
          </code>
          <Button size="sm" variant="secondary" onClick={() => void copy()} data-testid="secret-copy">
            <IconCopy />
            {copied ? '已复制' : '复制'}
          </Button>
        </div>
        <p className="text-[11px] text-slate-400 dark:text-slate-500">
          该 key 只能调用 <code>/v1/*</code>，不能访问管理端接口。
        </p>
      </div>
    </Dialog>
  )
}
