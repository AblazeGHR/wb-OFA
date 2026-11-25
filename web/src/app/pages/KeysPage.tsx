import { useMemo, useState } from 'react'
import { describeError } from '../../lib/api'
import { cn } from '../../lib/cn'
import { useNow } from '../../lib/clock'
import { formatDateTime, formatRelative } from '../../lib/format'
import type { KeyView } from '../../lib/types'
import { Badge } from '../../app/ui/Badge'
import { Button } from '../../app/ui/Button'
import { Dialog } from '../../app/ui/Dialog'
import { Skeleton } from '../../app/ui/Skeleton'
import { useToast } from '../../app/ui/toast'
import { IconAlert, IconKey, IconRefresh } from '../../app/ui/icons'
import { KeySecretDialog } from '../../features/gateway/KeySecretDialog'
import { CreateKeyDialog } from '../../features/gateway/CreateKeyDialog'
import { KeyDetailPanel } from '../../features/gateway/KeyDetailPanel'
import {
  keyStatus,
  keyStatusTone,
  KEY_STATUS_LABEL,
  quotaLabel,
  quotaPercent,
} from '../../features/gateway/presentation'
import { useDeleteKey, useKeys, useRotateKey, useUpdateKey } from '../../features/gateway/queries'

const KEY_GRID =
  'grid grid-cols-[minmax(150px,1.4fr)_112px_84px_minmax(150px,1.2fr)_72px_112px_112px_196px] items-center gap-3 px-4'

type ConfirmKind = 'rotate' | 'disable' | 'enable' | 'delete'

interface SecretState {
  mode: 'create' | 'rotate'
  secret: string
  keyName: string
}

const CONFIRM_COPY: Record<ConfirmKind, { title: string; body: string; label: string }> = {
  rotate: {
    title: '轮换密钥',
    body: '轮换后旧明文立即失效，所有使用旧 key 的客户端都会在下一次请求时收到 401。',
    label: '轮换',
  },
  disable: {
    title: '停用密钥',
    body: '停用后该 key 的下一次请求会返回 401（key_disabled），可随时重新启用。',
    label: '停用',
  },
  enable: {
    title: '启用密钥',
    body: '启用后该 key 立即恢复可用（仍受配额/白名单/过期时间限制）。',
    label: '启用',
  },
  delete: {
    title: '删除密钥',
    body: '删除不可撤销，该 key 的 IP 记录也会一并移除，历史用量仍保留在统计里。',
    label: '删除',
  },
}

/** 密钥页：列表 + 创建（明文一次性）+ 轮换/停用/删除 + 用量详情。 */
export default function KeysPage() {
  const { data, isPending, isError, error, refetch, isFetching } = useKeys()
  const updateKey = useUpdateKey()
  const deleteKey = useDeleteKey()
  const rotateKey = useRotateKey()
  const toast = useToast()
  const now = useNow()

  const [createOpen, setCreateOpen] = useState(false)
  const [secretState, setSecretState] = useState<SecretState | null>(null)
  const [confirm, setConfirm] = useState<{ kind: ConfirmKind; key: KeyView } | null>(null)
  const [detail, setDetail] = useState<KeyView | null>(null)

  const keys = data?.keys ?? []
  const activeCount = useMemo(() => keys.filter((key) => keyStatus(key) === 'active').length, [keys])

  const runConfirm = () => {
    if (!confirm) return
    const { kind, key } = confirm
    const done = () => {
      setConfirm(null)
      toast.push(`已${CONFIRM_COPY[kind].label}「${key.name || key.prefix}」`, 'success')
    }
    const fail = (mutationError: unknown) => toast.push(describeError(mutationError), 'error')

    if (kind === 'rotate') {
      rotateKey.mutate(key.id, {
        onSuccess: (result) => {
          setConfirm(null)
          setSecretState({ mode: 'rotate', secret: result.secret, keyName: result.key.name || result.key.prefix })
        },
        onError: fail,
      })
      return
    }
    if (kind === 'delete') {
      deleteKey.mutate(key.id, { onSuccess: done, onError: fail })
      return
    }
    updateKey.mutate(
      { id: key.id, patch: { disabled: kind === 'disable' } },
      { onSuccess: done, onError: fail },
    )
  }

  const pending = updateKey.isPending || deleteKey.isPending || rotateKey.isPending
  const confirmError = updateKey.error ?? deleteKey.error ?? rotateKey.error

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">网关密钥</h1>
            {keys.length > 0 ? <Badge tone="neutral">{keys.length}</Badge> : null}
            {keys.length > 0 ? <Badge tone="success">{activeCount} 启用</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            {data ? `快照 ${formatRelative(data.snapshotAt, now)} · ` : ''}
            key 只能调用 <code>/v1/*</code>；明文只在创建/轮换时展示一次
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button
            variant="secondary"
            loading={isFetching && !isPending}
            onClick={() => void refetch()}
            data-testid="keys-refresh"
          >
            <IconRefresh />
            刷新
          </Button>
          <Button variant="primary" onClick={() => setCreateOpen(true)} data-testid="key-create">
            <IconKey />
            新建密钥
          </Button>
        </div>
      </div>

      {isError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <span className="flex items-center gap-2">
            <IconAlert className="h-4 w-4 shrink-0" />
            无法加载密钥：{describeError(error)}
          </span>
          <Button size="sm" variant="secondary" onClick={() => void refetch()}>
            重试
          </Button>
        </div>
      ) : null}

      {isPending ? (
        <div className="space-y-2" aria-busy="true" aria-label="正在加载密钥">
          <Skeleton className="h-10 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
        </div>
      ) : null}

      {!isPending && !isError && keys.length === 0 ? (
        <div
          data-testid="keys-empty"
          className="rounded-2xl border border-dashed border-slate-300 bg-white/70 px-6 py-16 text-center dark:border-slate-700 dark:bg-slate-900/40"
        >
          <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500">
            <IconKey className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-sm font-semibold text-slate-900 dark:text-slate-100">还没有密钥</h2>
          <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            新建一个 key 才能调用网关。明文只在创建成功时出现一次。
          </p>
          <Button variant="primary" className="mt-4" onClick={() => setCreateOpen(true)}>
            新建密钥
          </Button>
        </div>
      ) : null}

      {keys.length > 0 ? (
        <div
          role="table"
          aria-label="密钥列表"
          data-testid="keys-table"
          className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-900"
        >
          <div className="overflow-x-auto scrollbar-thin">
            <div className="min-w-[1060px]">
              <div
                role="row"
                className={cn(
                  KEY_GRID,
                  'sticky top-0 z-10 h-10 border-b border-slate-200 bg-slate-50/95 text-xs font-medium text-slate-500 dark:border-slate-800 dark:bg-slate-900/95 dark:text-slate-400',
                )}
              >
                {['名称', '前缀', '状态', '配额', '版本', '过期', '最近使用', '操作'].map((column) => (
                  <div key={column} role="columnheader" className="truncate">
                    {column}
                  </div>
                ))}
              </div>

              {keys.map((key) => {
                const status = keyStatus(key)
                const percent = quotaPercent(key)
                return (
                  <div
                    key={key.id}
                    role="row"
                    data-testid={`key-row-${key.id}`}
                    className={cn(KEY_GRID, 'border-t border-slate-100 py-2.5 text-sm dark:border-slate-800')}
                  >
                    <div role="cell" className="min-w-0">
                      <button
                        type="button"
                        className="block max-w-full truncate text-left font-medium text-slate-800 hover:text-indigo-600 hover:underline dark:text-slate-100 dark:hover:text-indigo-300"
                        onClick={() => setDetail(key)}
                        data-testid={`key-open-${key.id}`}
                      >
                        {key.name || '未命名'}
                      </button>
                      <div className="truncate text-[11px] text-slate-400 dark:text-slate-500">
                        {key.ipCount} 个来源 IP
                      </div>
                    </div>

                    <div role="cell" className="truncate font-mono text-[11px] text-slate-500 dark:text-slate-400">
                      {key.prefix}…
                    </div>

                    <div role="cell">
                      <Badge tone={keyStatusTone(status)}>{KEY_STATUS_LABEL[status]}</Badge>
                    </div>

                    <div role="cell" className="min-w-0">
                      <div className="truncate text-xs tabular-nums text-slate-600 dark:text-slate-300">
                        {quotaLabel(key)}
                      </div>
                      {percent !== null ? (
                        <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
                          <div
                            className={cn(
                              'h-full rounded-full',
                              percent >= 90 ? 'bg-rose-500' : 'bg-indigo-500',
                            )}
                            style={{ width: `${percent}%` }}
                          />
                        </div>
                      ) : null}
                    </div>

                    <div role="cell" className="truncate text-xs text-slate-500 dark:text-slate-400">
                      {key.variantLimit ? (key.variantLimit === 'cn' ? '国内版' : '国际版') : '不限'}
                    </div>

                    <div role="cell" className="truncate text-xs tabular-nums text-slate-500 dark:text-slate-400">
                      {key.expiresAt ? formatDateTime(key.expiresAt) : '永久'}
                    </div>

                    <div role="cell" className="truncate text-xs tabular-nums text-slate-500 dark:text-slate-400">
                      {key.lastUsedAt ? formatRelative(key.lastUsedAt, now) : '从未使用'}
                    </div>

                    <div role="cell" className="flex flex-wrap items-center justify-end gap-1">
                      <Button size="sm" variant="ghost" onClick={() => setDetail(key)} data-testid={`key-detail-${key.id}`}>
                        详情
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setConfirm({ kind: 'rotate', key })}
                        data-testid={`key-rotate-${key.id}`}
                      >
                        轮换
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setConfirm({ kind: key.disabled ? 'enable' : 'disable', key })}
                        data-testid={`key-toggle-${key.id}`}
                      >
                        {key.disabled ? '启用' : '停用'}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        className="text-rose-600 hover:text-rose-500 dark:text-rose-400"
                        onClick={() => setConfirm({ kind: 'delete', key })}
                        data-testid={`key-delete-${key.id}`}
                      >
                        删除
                      </Button>
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
        </div>
      ) : null}

      <CreateKeyDialog
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={(result) =>
          setSecretState({ mode: 'create', secret: result.secret, keyName: result.key.name || result.key.prefix })
        }
      />

      <KeySecretDialog
        open={secretState !== null}
        secret={secretState?.secret ?? null}
        keyName={secretState?.keyName ?? ''}
        mode={secretState?.mode ?? 'create'}
        onClose={() => setSecretState(null)}
      />

      <Dialog
        open={confirm !== null}
        onClose={() => {
          if (!pending) setConfirm(null)
        }}
        title={confirm ? CONFIRM_COPY[confirm.kind].title : ''}
        description={confirm ? CONFIRM_COPY[confirm.kind].body : ''}
        dismissible={!pending}
        footer={
          <>
            <Button variant="secondary" onClick={() => setConfirm(null)} disabled={pending}>
              取消
            </Button>
            <Button
              variant={confirm?.kind === 'delete' ? 'danger' : 'primary'}
              loading={pending}
              onClick={runConfirm}
              data-testid="key-confirm"
            >
              {confirm ? CONFIRM_COPY[confirm.kind].label : '确认'}
            </Button>
          </>
        }
      >
        <p className="text-sm text-slate-600 dark:text-slate-300">
          目标：<span className="font-medium">{confirm?.key.name || confirm?.key.prefix}</span>
        </p>
        {confirmError ? (
          <p role="alert" className="mt-2 text-xs text-rose-600 dark:text-rose-400">
            {describeError(confirmError)}
          </p>
        ) : null}
      </Dialog>

      <KeyDetailPanel
        open={detail !== null}
        keyId={detail?.id ?? null}
        keyName={detail?.name || detail?.prefix || ''}
        onClose={() => setDetail(null)}
      />
    </div>
  )
}
