import { useEffect, useState } from 'react'
import { Dialog } from '../../app/ui/Dialog'
import { Button } from '../../app/ui/Button'
import { IconAlert } from '../../app/ui/icons'
import { describeError } from '../../lib/api'
import type { KeySecretResponse } from '../../lib/types'
import { useCreateKey } from './queries'
import { EMPTY_KEY_DRAFT, NAME_MAX, buildKeyPayload, type KeyDraft } from './validators'

const FIELD_CLASSES =
  'mt-1 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-sm text-slate-900 ' +
  'placeholder:text-slate-400 focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder:text-slate-500 ' +
  'aria-[invalid=true]:border-rose-400'

export interface CreateKeyDialogProps {
  open: boolean
  onClose: () => void
  /** 成功后把一次性明文交给调用方展示。 */
  onCreated: (result: KeySecretResponse) => void
}

/** 新建密钥：字段校验与后端一致（name/expiresAt/maxIps/tokenQuota/IP/模型白名单）。 */
export function CreateKeyDialog({ open, onClose, onCreated }: CreateKeyDialogProps) {
  const [draft, setDraft] = useState<KeyDraft>(EMPTY_KEY_DRAFT)
  const [problems, setProblems] = useState<string[]>([])
  const mutation = useCreateKey()

  useEffect(() => {
    if (!open) return
    setDraft(EMPTY_KEY_DRAFT)
    setProblems([])
    mutation.reset()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const update = (patch: Partial<KeyDraft>) => {
    setDraft((previous) => ({ ...previous, ...patch }))
    setProblems([])
  }

  const submit = () => {
    const built = buildKeyPayload(draft)
    if (!built.ok) {
      setProblems(built.problems)
      return
    }
    setProblems([])
    mutation.mutate(built.payload, {
      onSuccess: (result) => {
        onCreated(result)
        onClose()
      },
    })
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="新建密钥"
      description="明文只在创建成功时展示一次；字段留空表示不限。"
      dismissible={!mutation.isPending}
      className="max-w-lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={mutation.isPending}>
            取消
          </Button>
          <Button
            variant="primary"
            onClick={submit}
            loading={mutation.isPending}
            data-testid="key-create-submit"
          >
            创建
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <label className="block text-xs text-slate-500 dark:text-slate-400">
          名称（必填）
          <input
            value={draft.name}
            onChange={(event) => update({ name: event.target.value })}
            maxLength={NAME_MAX}
            placeholder="例如：本地开发"
            aria-label="密钥名称"
            aria-invalid={problems.some((problem) => problem.startsWith('name'))}
            data-testid="key-name"
            className={FIELD_CLASSES}
          />
        </label>

        <div className="grid grid-cols-2 gap-3">
          <label className="block text-xs text-slate-500 dark:text-slate-400">
            限定版本
            <select
              value={draft.variantLimit}
              onChange={(event) => update({ variantLimit: event.target.value as KeyDraft['variantLimit'] })}
              aria-label="限定版本"
              data-testid="key-variant"
              className={FIELD_CLASSES}
            >
              <option value="">不限</option>
              <option value="cn">仅国内版</option>
              <option value="ai">仅国际版</option>
            </select>
          </label>

          <label className="block text-xs text-slate-500 dark:text-slate-400">
            Token 配额
            <input
              value={draft.tokenQuota}
              onChange={(event) => update({ tokenQuota: event.target.value })}
              inputMode="numeric"
              placeholder="不限"
              aria-label="Token 配额"
              data-testid="key-quota"
              className={FIELD_CLASSES}
            />
          </label>

          <label className="block text-xs text-slate-500 dark:text-slate-400">
            最大 IP 数
            <input
              value={draft.maxIps}
              onChange={(event) => update({ maxIps: event.target.value })}
              inputMode="numeric"
              placeholder="不限（1-1000）"
              aria-label="最大 IP 数"
              data-testid="key-max-ips"
              className={FIELD_CLASSES}
            />
          </label>

          <label className="block text-xs text-slate-500 dark:text-slate-400">
            过期时间
            <input
              type="datetime-local"
              value={draft.expiresAt}
              onChange={(event) => update({ expiresAt: event.target.value })}
              aria-label="过期时间"
              data-testid="key-expires"
              className={FIELD_CLASSES}
            />
          </label>
        </div>

        <label className="block text-xs text-slate-500 dark:text-slate-400">
          IP 白名单（每行一个 IP 或 CIDR，留空表示不限）
          <textarea
            value={draft.ipAllowlist}
            onChange={(event) => update({ ipAllowlist: event.target.value })}
            rows={2}
            placeholder={'127.0.0.1\n192.168.1.0/24'}
            aria-label="IP 白名单"
            data-testid="key-ip-list"
            className={FIELD_CLASSES}
          />
        </label>

        <label className="block text-xs text-slate-500 dark:text-slate-400">
          模型白名单（每行一个模型 id，留空表示不限）
          <textarea
            value={draft.modelAllowlist}
            onChange={(event) => update({ modelAllowlist: event.target.value })}
            rows={2}
            placeholder="hunyuan-large"
            aria-label="模型白名单"
            data-testid="key-model-list"
            className={FIELD_CLASSES}
          />
        </label>

        {problems.length > 0 ? (
          <div
            role="alert"
            data-testid="key-create-problems"
            className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
          >
            <p className="font-medium">请先修正：</p>
            <ul className="mt-1 list-inside list-disc space-y-0.5">
              {problems.map((problem) => (
                <li key={problem}>{problem}</li>
              ))}
            </ul>
          </div>
        ) : null}

        {mutation.isError ? (
          <p
            role="alert"
            data-testid="key-create-error"
            className="flex items-start gap-1.5 text-xs text-rose-600 dark:text-rose-400"
          >
            <IconAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            {describeError(mutation.error)}
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
