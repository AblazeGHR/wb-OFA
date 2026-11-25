import { describeError } from '../../lib/api'
import { useToast } from '../../app/ui/toast'
import { Dialog } from '../../app/ui/Dialog'
import { Button } from '../../app/ui/Button'
import { useDeleteAccount } from './queries'
import type { Account } from '../../lib/types'

export interface DeleteAccountDialogProps {
  account: Account | null
  onClose: () => void
}

/** 删除账号二次确认：不可撤销，文案说明凭据会一并移除。 */
export function DeleteAccountDialog({ account, onClose }: DeleteAccountDialogProps) {
  const deletion = useDeleteAccount()
  const toast = useToast()
  const displayName = account ? account.nickname || account.id : ''

  const handleConfirm = () => {
    if (!account) return
    deletion.mutate(account.id, {
      onSuccess: () => {
        toast.push(`已删除账号「${displayName}」`, 'success')
        deletion.reset()
        onClose()
      },
      onError: (error) => {
        toast.push(describeError(error), 'error')
      },
    })
  }

  return (
    <Dialog
      open={account !== null}
      onClose={() => {
        if (!deletion.isPending) onClose()
      }}
      title="删除账号"
      description="删除后本机保存的凭据会一并移除，之后需要重新扫码登录。"
      dismissible={!deletion.isPending}
      footer={
        <>
          <Button
            variant="secondary"
            onClick={onClose}
            disabled={deletion.isPending}
            data-testid="delete-cancel"
          >
            取消
          </Button>
          <Button
            variant="danger"
            loading={deletion.isPending}
            onClick={handleConfirm}
            data-testid="delete-confirm"
          >
            删除
          </Button>
        </>
      }
    >
      <p className="text-sm text-slate-600 dark:text-slate-300">
        即将删除
        <span className="mx-1 font-medium text-slate-900 dark:text-slate-100">
          「{displayName}」
        </span>
        {account ? (
          <span className="font-mono text-xs text-slate-400 dark:text-slate-500">
            {account.uidMasked}
          </span>
        ) : null}
        。
      </p>
      {deletion.isError ? (
        <p role="alert" className="mt-3 text-xs text-rose-600 dark:text-rose-400">
          {describeError(deletion.error)}
        </p>
      ) : null}
    </Dialog>
  )
}
