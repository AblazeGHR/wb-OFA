import { useRef, useState } from 'react'
import { api, describeError } from '../../lib/api'
import type { Account, AccountsImportResult, AccountExportItem, Variant } from '../../lib/types'
import { Button } from '../../app/ui/Button'
import { Dialog } from '../../app/ui/Dialog'
import { useToast } from '../../app/ui/toast'

const INPUT_CLASSES =
  'w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 outline-none transition focus:border-indigo-400 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100'

function stamp(): string {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}`
}

function safeName(name: string): string {
  return name.replace(/[\\/:*?"<>|\s]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40) || 'account'
}

function downloadJson(filename: string, payload: unknown): void {
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.style.display = 'none'
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export interface ExportAccountsDialogProps {
  open: boolean
  onClose: () => void
  /** 不传表示导出全部账号 */
  account?: Account | null
}

/** 导出凭据确认弹窗：导出完整 access/refresh token，必须勾选确认。 */
export function ExportAccountsDialog({ open, onClose, account }: ExportAccountsDialogProps) {
  const toast = useToast()
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const label = account ? account.nickname || account.uidMasked || account.id : '全部账号'
  const close = () => {
    if (busy) return
    setConfirmed(false)
    setError(null)
    onClose()
  }

  const run = async () => {
    if (!confirmed || busy) return
    setBusy(true)
    setError(null)
    try {
      const payload = await api.exportAccounts({
        accountId: account?.id,
        includeSecrets: true,
        confirm: true,
      })
      const filename = account
        ? `ofa-account-${safeName(label)}-${stamp()}.json`
        : `ofa-accounts-all-${stamp()}.json`
      downloadJson(filename, payload)
      toast.push(`已导出 ${payload.accounts.length} 个账号（含明文凭据）`, 'success')
      setConfirmed(false)
      onClose()
    } catch (err) {
      setError(describeError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={close}
      title={account ? '导出此账号凭据' : '导出全部账号凭据'}
      description={`${label} · 将下载包含完整 accessToken / refreshToken 的 JSON`}
      footer={
        <>
          <Button variant="secondary" onClick={close} disabled={busy}>
            取消
          </Button>
          <Button variant="primary" onClick={() => void run()} disabled={!confirmed || busy} data-testid="export-confirm">
            {busy ? '导出中…' : '下载 JSON'}
          </Button>
        </>
      }
    >
      <div className="space-y-3 text-sm">
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-relaxed text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
          导出的文件是<strong>明文凭据</strong>，任何拿到文件的人都能直接使用这些账号。仅在本机保存，
          迁移完成后删除；不要上传网盘、聊天工具或提交到 Git。
        </div>
        <label className="flex items-start gap-2 text-xs text-slate-600 dark:text-slate-300">
          <input
            type="checkbox"
            checked={confirmed}
            onChange={(event) => setConfirmed(event.target.checked)}
            data-testid="export-confirm-check"
            className="mt-0.5"
          />
          <span>我已知晓文件包含明文 token，仅在本机保存并妥善保管。</span>
        </label>
        {error ? (
          <p role="alert" className="text-xs text-rose-600 dark:text-rose-400">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

export interface ImportAccountsDialogProps {
  open: boolean
  onClose: () => void
  onImported: () => void
}

/** 导入弹窗：文件/JSON 文本导入（先 dry-run 再 apply）或直接粘贴官方 CODEBUDDY_AUTH_TOKEN。 */
export function ImportAccountsDialog({ open, onClose, onImported }: ImportAccountsDialogProps) {
  const toast = useToast()
  const fileRef = useRef<HTMLInputElement>(null)
  const [tab, setTab] = useState<'file' | 'token'>('file')
  const [fileText, setFileText] = useState('')
  const [accounts, setAccounts] = useState<AccountExportItem[] | null>(null)
  const [preview, setPreview] = useState<AccountsImportResult | null>(null)
  const [overwrite, setOverwrite] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [token, setToken] = useState('')
  const [variant, setVariant] = useState<'auto' | Variant>('auto')
  const [nickname, setNickname] = useState('')

  const reset = () => {
    setFileText('')
    setAccounts(null)
    setPreview(null)
    setOverwrite(false)
    setError(null)
    setToken('')
    setVariant('auto')
    setNickname('')
    if (fileRef.current) fileRef.current.value = ''
  }

  const close = () => {
    if (busy) return
    reset()
    onClose()
  }

  const parseAccounts = (text: string): AccountExportItem[] => {
    const raw: unknown = JSON.parse(text)
    const list = Array.isArray(raw) ? raw : (raw as { accounts?: unknown })?.accounts
    if (!Array.isArray(list)) throw new Error('文件缺少 accounts 数组')
    return list as AccountExportItem[]
  }

  const readFile = async (file: File) => {
    setError(null)
    setPreview(null)
    try {
      const text = await file.text()
      setFileText(text)
    } catch {
      setError('无法读取文件')
    }
  }

  const precheck = async (targetText = fileText) => {
    setError(null)
    setBusy(true)
    try {
      const parsed = parseAccounts(targetText)
      setAccounts(parsed)
      const result = await api.importAccounts({ accounts: parsed, dryRun: true })
      setPreview(result)
    } catch (err) {
      setAccounts(null)
      setPreview(null)
      setError(err instanceof SyntaxError ? '不是合法的 JSON 文件' : describeError(err))
    } finally {
      setBusy(false)
    }
  }

  const apply = async () => {
    if (!accounts || busy) return
    setBusy(true)
    setError(null)
    try {
      const result = await api.importAccounts({ accounts, dryRun: false, overwrite })
      toast.push(
        `导入完成：新增 ${result.summary.create}，更新 ${result.summary.update}，跳过 ${result.summary.skip}，无效 ${result.summary.invalid}`,
        'success',
      )
      onImported()
      reset()
      onClose()
    } catch (err) {
      setError(describeError(err))
    } finally {
      setBusy(false)
    }
  }

  const submitToken = async () => {
    if (!token.trim() || busy) return
    setBusy(true)
    setError(null)
    try {
      const result = await api.createTokenAccount({
        token: token.trim(),
        ...(variant === 'auto' ? {} : { variant }),
        ...(nickname.trim() ? { nickname: nickname.trim() } : {}),
      })
      toast.push(
        result.created ? `已添加 Token 账号：${result.account.nickname}` : `已更新 Token 账号：${result.account.nickname}`,
        'success',
      )
      onImported()
      reset()
      onClose()
    } catch (err) {
      setError(describeError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={close}
      title="导入账号"
      description="从 OFA 导出文件迁移，或粘贴官方 CODEBUDDY_AUTH_TOKEN"
      className="sm:max-w-xl"
      footer={
        tab === 'file' ? (
          <>
            <Button variant="secondary" onClick={close} disabled={busy}>
              取消
            </Button>
            <Button
              variant="secondary"
              onClick={() => void precheck()}
              disabled={!fileText.trim() || busy}
              data-testid="import-precheck"
            >
              预检
            </Button>
            <Button
              variant="primary"
              onClick={() => void apply()}
              disabled={!preview || busy || preview.summary.create + preview.summary.update === 0}
              data-testid="import-apply"
            >
              {busy ? '导入中…' : '确认导入'}
            </Button>
          </>
        ) : (
          <>
            <Button variant="secondary" onClick={close} disabled={busy}>
              取消
            </Button>
            <Button
              variant="primary"
              onClick={() => void submitToken()}
              disabled={!token.trim() || busy}
              data-testid="token-account-submit"
            >
              {busy ? '保存中…' : '保存为账号'}
            </Button>
          </>
        )
      }
    >
      <div className="space-y-4">
        <div className="flex gap-1 rounded-lg bg-slate-100 p-1 text-xs dark:bg-slate-800">
          <button
            type="button"
            onClick={() => {
              setTab('file')
              setError(null)
            }}
            data-testid="import-tab-file"
            className={`flex-1 rounded-md px-3 py-1.5 font-medium ${tab === 'file' ? 'bg-white text-slate-900 shadow-sm dark:bg-slate-900 dark:text-slate-100' : 'text-slate-500 dark:text-slate-400'}`}
          >
            账号文件
          </button>
          <button
            type="button"
            onClick={() => {
              setTab('token')
              setError(null)
            }}
            data-testid="import-tab-token"
            className={`flex-1 rounded-md px-3 py-1.5 font-medium ${tab === 'token' ? 'bg-white text-slate-900 shadow-sm dark:bg-slate-900 dark:text-slate-100' : 'text-slate-500 dark:text-slate-400'}`}
          >
            官方 Token
          </button>
        </div>

        {tab === 'file' ? (
          <div className="space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <input
                ref={fileRef}
                type="file"
                accept="application/json,.json"
                data-testid="import-file"
                onChange={(event) => {
                  const file = event.target.files?.[0]
                  if (file) void readFile(file)
                }}
                className="block w-full text-xs text-slate-500 file:mr-3 file:rounded-lg file:border-0 file:bg-slate-100 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-slate-700 dark:text-slate-400 dark:file:bg-slate-800 dark:file:text-slate-200"
              />
            </div>
            <textarea
              value={fileText}
              onChange={(event) => {
                setFileText(event.target.value)
                setPreview(null)
                setAccounts(null)
              }}
              placeholder="或直接粘贴导出的 JSON 内容"
              rows={4}
              data-testid="import-json-text"
              className={`${INPUT_CLASSES} font-mono text-xs`}
            />
            <label className="flex items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
              <input
                type="checkbox"
                checked={overwrite}
                onChange={(event) => setOverwrite(event.target.checked)}
                data-testid="import-overwrite"
              />
              覆盖已存在账号的凭据（按 variant + uid 匹配）
            </label>
            {preview ? (
              <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-800/60" data-testid="import-preview">
                <div className="font-medium text-slate-700 dark:text-slate-200">
                  预检结果：新增 {preview.summary.create}，更新 {preview.summary.update}，跳过 {preview.summary.skip}，无效{' '}
                  {preview.summary.invalid}
                </div>
                {preview.results.some((item) => item.status === 'invalid') ? (
                  <ul className="mt-1 space-y-0.5 text-rose-600 dark:text-rose-400">
                    {preview.results
                      .filter((item) => item.status === 'invalid')
                      .slice(0, 5)
                      .map((item) => (
                        <li key={item.index}>
                          #{item.index + 1} {item.uidMasked || item.variant || '条目'}：{item.reason}
                        </li>
                      ))}
                  </ul>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : (
          <div className="space-y-3 text-sm">
            <textarea
              value={token}
              onChange={(event) => setToken(event.target.value)}
              placeholder="粘贴 CODEBUDDY_AUTH_TOKEN（JWT）"
              rows={5}
              data-testid="token-account-input"
              className={`${INPUT_CLASSES} font-mono text-xs`}
            />
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1 text-xs text-slate-600 dark:text-slate-300">
                <span>版本</span>
                <select
                  value={variant}
                  onChange={(event) => setVariant(event.target.value as 'auto' | Variant)}
                  data-testid="token-account-variant"
                  className={INPUT_CLASSES}
                >
                  <option value="auto">自动（从 iss 判断）</option>
                  <option value="cn">国内版</option>
                  <option value="ai">国际版</option>
                </select>
              </label>
              <label className="space-y-1 text-xs text-slate-600 dark:text-slate-300">
                <span>昵称（可选）</span>
                <input
                  value={nickname}
                  onChange={(event) => setNickname(event.target.value)}
                  placeholder="留空则用 token 内昵称"
                  data-testid="token-account-nickname"
                  className={INPUT_CLASSES}
                />
              </label>
            </div>
            <p className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs leading-relaxed text-slate-600 dark:border-slate-700 dark:bg-slate-800/60 dark:text-slate-300">
              仅保存 access token，没有 refreshToken，<strong>不能自动续期</strong>；过期后需重新粘贴。
              已有同 uid 扫码账号时会保留其 refreshToken。
            </p>
          </div>
        )}

        {error ? (
          <p role="alert" data-testid="import-error" className="text-xs text-rose-600 dark:text-rose-400">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
