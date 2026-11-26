import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Dialog } from '../../app/ui/Dialog'
import { Button } from '../../app/ui/Button'
import { useToast } from '../../app/ui/toast'
import { api, describeError } from '../../lib/api'
import { useNow } from '../../lib/clock'
import { cn } from '../../lib/cn'
import {
  flowStatusLabel,
  formatCountdown,
  isExpiredAt,
  isTerminalFlowStatus,
  variantLabel,
} from '../../lib/format'
import type { LoginStartResponse, LoginFlow, Variant } from '../../lib/types'
import { IconAlert, IconCheck, IconQrCode, IconRefresh, IconSpinner } from '../../app/ui/icons'
import { accountsQueryKey } from '../accounts/queries'

type Stage =
  | { kind: 'choose' }
  | { kind: 'active'; start: LoginStartResponse }
  | { kind: 'failed'; variant: Variant; message: string }

export interface LoginDialogProps {
  open: boolean
  onClose: () => void
}

const VARIANTS: Variant[] = ['cn', 'ai']

const VARIANT_HINT: Record<Variant, string> = {
  cn: '国内站账号（腾讯 copilot）',
  ai: '国际站账号',
}

/**
 * 扫码登录弹窗。
 *
 * 状态机：选择版本 → 展示二维码 → 按后端 `pollIntervalMs` 轮询 status；
 * `confirmed` 自动关闭并刷新账号列表，`expired` 可重新获取。
 * 契约不含 token，这里也不做任何凭据展示。
 */
export function LoginDialog({ open, onClose }: LoginDialogProps) {
  const queryClient = useQueryClient()
  const toast = useToast()
  const now = useNow()
  const [stage, setStage] = useState<Stage>({ kind: 'choose' })
  const confirmedFlowRef = useRef<string | null>(null)

  const startMutation = useMutation({
    mutationFn: (variant: Variant) => api.startLogin(variant),
    onSuccess: (response) => {
      confirmedFlowRef.current = null
      setStage({ kind: 'active', start: response })
    },
    onError: (error, variant) => {
      setStage({ kind: 'failed', variant, message: describeError(error) })
    },
  })

  // 关闭后回到初始状态，下次打开重新选择版本
  useEffect(() => {
    if (open) return
    setStage({ kind: 'choose' })
    confirmedFlowRef.current = null
    startMutation.reset()
    // startMutation 引用稳定，不参与依赖
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const activeStart = stage.kind === 'active' ? stage.start : null
  const flowId = activeStart?.flowId ?? null

  const flowQuery = useQuery<LoginFlow>({
    queryKey: ['login-flow', flowId],
    queryFn: ({ signal }) => api.getLoginFlow(flowId as string, signal),
    enabled: flowId !== null,
    refetchInterval: (query) => {
      const data = query.state.data
      if (data && isTerminalFlowStatus(data.status)) return false
      return activeStart?.pollIntervalMs ?? 1_500
    },
    staleTime: 0,
    gcTime: 60_000,
    retry: 1,
  })

  const flow = flowQuery.data ?? null
  const status = flow?.status ?? 'pending'
  const serverExpired = status === 'expired'
  const countdownExpired = activeStart ? isExpiredAt(activeStart.expiresAt, now) : false
  const expired = Boolean(activeStart) && (serverExpired || (countdownExpired && status !== 'confirmed'))
  const confirmed = status === 'confirmed'
  const failedStatus = status === 'error' || status === 'cancelled'
  const stopping = confirmed || expired || failedStatus

  // confirmed：刷新列表 → 提示 → 自动关闭（只处理一次）
  useEffect(() => {
    if (!open || !flow || flow.status !== 'confirmed') return
    if (confirmedFlowRef.current === flow.flowId) return
    confirmedFlowRef.current = flow.flowId
    void queryClient.invalidateQueries({ queryKey: accountsQueryKey })
    const nickname = flow.account?.nickname
    toast.push(nickname ? `已添加账号「${nickname}」` : '账号已添加', 'success')
    onClose()
  }, [flow, open, onClose, queryClient, toast])

  const handleCancel = useCallback(() => {
    if (flowId && !stopping) {
      // 失败不影响关闭：confirmed 时后端本来就返回 409
      void api.cancelLogin(flowId).catch(() => undefined)
    }
    onClose()
  }, [flowId, stopping, onClose])

  const startVariant = useCallback(
    (variant: Variant) => {
      startMutation.mutate(variant)
    },
    [startMutation],
  )

  const retry = useCallback(() => {
    const variant = stage.kind === 'active' ? stage.start.variant : stage.kind === 'failed' ? stage.variant : 'cn'
    startMutation.mutate(variant)
  }, [stage, startMutation])

  return (
    <Dialog
      open={open}
      onClose={handleCancel}
      title="添加账号"
      description="用对应版本的客户端扫码登录，凭据只保存在本机加密存储中。"
      dismissible={!startMutation.isPending}
      footer={
        stage.kind === 'choose' ? (
          <Button variant="secondary" onClick={onClose} data-testid="login-cancel">
            取消
          </Button>
        ) : (
          <Button
            variant="secondary"
            onClick={handleCancel}
            disabled={startMutation.isPending}
            data-testid="login-cancel"
          >
            {confirmed ? '关闭' : '取消登录'}
          </Button>
        )
      }
    >
      {stage.kind === 'choose' ? (
        <div className="space-y-3" data-testid="login-choose">
          <p className="text-sm text-slate-600 dark:text-slate-300">
            选择要登录的版本，二维码有效期约 5 分钟。
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            {VARIANTS.map((variant) => (
              <button
                key={variant}
                type="button"
                disabled={startMutation.isPending}
                onClick={() => startVariant(variant)}
                className={cn(
                  'rounded-xl border border-slate-200 p-3 text-left transition-colors',
                  'hover:border-indigo-400 hover:bg-indigo-50/50 disabled:cursor-not-allowed disabled:opacity-60',
                  'dark:border-slate-700 dark:hover:border-indigo-500 dark:hover:bg-indigo-500/10',
                )}
              >
                <div className="text-sm font-medium text-slate-900 dark:text-slate-100">
                  {variantLabel(variant)}
                </div>
                <div className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                  {VARIANT_HINT[variant]}
                </div>
              </button>
            ))}
          </div>
          {startMutation.isPending ? (
            <p className="flex items-center gap-1.5 text-xs text-slate-500" role="status">
              <IconSpinner /> 正在获取二维码…
            </p>
          ) : null}
        </div>
      ) : null}

      {stage.kind === 'active' && activeStart ? (
        <div className="flex flex-col items-center gap-3">
          {/*
           * 二维码容器刻意固定白底/浅色边框：扫码识别依赖高对比度，
           * 夜晚主题也不跟随深色卡片（这是本页唯一保留白底的区域）。
           */}
          <div className="relative rounded-xl border border-slate-200 bg-white p-2 dark:border-slate-700">
            <img
              data-testid="login-qr"
              src={activeStart.qrImageDataUrl}
              alt="登录二维码"
              width={176}
              height={176}
              className="h-44 w-44 rounded-lg"
            />
            {expired ? (
              <div className="absolute inset-0 grid place-items-center rounded-xl bg-white/90 text-xs font-medium text-slate-500">
                二维码已过期
              </div>
            ) : null}
          </div>

          <div className="flex items-center gap-2 text-sm" aria-live="polite">
            <StatusIndicator confirmed={confirmed} failed={failedStatus} expired={expired} />
            <span
              data-testid="login-status"
              className={cn(
                confirmed
                  ? 'font-medium text-emerald-600 dark:text-emerald-400'
                  : expired || failedStatus
                    ? 'font-medium text-amber-600 dark:text-amber-400'
                    : 'text-slate-600 dark:text-slate-300',
              )}
            >
              {expired ? '二维码已过期，请重新获取' : flowStatusLabel(status)}
            </span>
          </div>

          <p className="text-xs text-slate-400 dark:text-slate-500">
            {variantLabel(activeStart.variant)} · 有效期剩余{' '}
            <span className="tabular-nums">{formatCountdown(activeStart.expiresAt, now)}</span>
          </p>

          {flow?.error && !expired ? (
            <p role="alert" className="text-xs text-rose-600 dark:text-rose-400">
              {flow.error}
            </p>
          ) : null}

          {flowQuery.isError ? (
            <p role="alert" className="flex items-center gap-1.5 text-xs text-rose-600 dark:text-rose-400">
              <IconAlert className="h-3.5 w-3.5" />
              {describeError(flowQuery.error)}
            </p>
          ) : null}

          {expired || failedStatus ? (
            <Button
              size="sm"
              variant="secondary"
              loading={startMutation.isPending}
              onClick={retry}
              data-testid="login-retry"
            >
              <IconRefresh />
              重新获取二维码
            </Button>
          ) : null}
        </div>
      ) : null}

      {stage.kind === 'failed' ? (
        <div className="space-y-3" data-testid="login-failed">
          <p role="alert" className="flex items-start gap-2 text-sm text-rose-600 dark:text-rose-400">
            <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{stage.message}</span>
          </p>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="secondary" onClick={() => startMutation.mutate(stage.variant)}>
              <IconRefresh />
              重试（{variantLabel(stage.variant)}）
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setStage({ kind: 'choose' })}>
              <IconQrCode />
              重新选择版本
            </Button>
          </div>
        </div>
      ) : null}
    </Dialog>
  )
}

function StatusIndicator({
  confirmed,
  failed,
  expired,
}: {
  confirmed: boolean
  failed: boolean
  expired: boolean
}) {
  if (confirmed) {
    return <IconCheck className="h-4 w-4 text-emerald-500" aria-hidden="true" />
  }
  if (failed || expired) {
    return <IconAlert className="h-4 w-4 text-amber-500" aria-hidden="true" />
  }
  return <IconSpinner className="h-4 w-4 text-indigo-500" aria-hidden="true" />
}
