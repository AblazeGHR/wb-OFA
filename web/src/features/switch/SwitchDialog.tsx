import { useEffect, useState } from 'react'
import { Dialog } from '../../app/ui/Dialog'
import { Button } from '../../app/ui/Button'
import { Switch } from '../../app/ui/Switch'
import { IconAlert } from '../../app/ui/icons'
import { useAccounts } from '../accounts/queries'
import { CLIENT_LABEL, CLIENT_TARGETS } from '../clients/presentation'
import { JobProgressBanner } from '../jobs/JobProgressBanner'
import { useJobToast } from '../jobs/useJobToast'
import { isTerminalJobStatus } from '../../lib/format'
import type { SwitchTarget } from '../../lib/types'
import { describeSwitchJobError } from './errors'
import { useSwitchJob } from './useSwitchJob'

const SELECT_CLASSES =
  'h-9 w-full rounded-lg border border-slate-200 bg-white px-2.5 text-sm text-slate-700 ' +
  'focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200'

const TARGET_OPTIONS: SwitchTarget[] = [...CLIENT_TARGETS, 'all']

const TARGET_LABEL: Record<SwitchTarget, string> = {
  ...CLIENT_LABEL,
  all: '全部客户端',
}

export interface SwitchDialogProps {
  open: boolean
  onClose: () => void
  /** 预填账号（账号页卡片入口）。 */
  accountId?: string
  /** 预填目标（本机页卡片入口）。 */
  target?: SwitchTarget
}

/** 切号弹窗：账号 + 目标 + 重启开关 → 202 后展示 job 进度。 */
export function SwitchDialog({ open, onClose, accountId, target }: SwitchDialogProps) {
  const { data: accountsData } = useAccounts()
  const accounts = accountsData?.accounts ?? []
  const [selectedAccount, setSelectedAccount] = useState('')
  const [selectedTarget, setSelectedTarget] = useState<SwitchTarget>('workbuddy')
  const [restart, setRestart] = useState(true)
  const [copySessions, setCopySessions] = useState(false)
  const controller = useSwitchJob()

  useJobToast(controller.job, '切号完成')

  useEffect(() => {
    if (!open) return
    controller.reset()
    setSelectedAccount(accountId ?? '')
    setSelectedTarget(target ?? 'workbuddy')
    setRestart(true)
    setCopySessions(false)
    // 只在打开/预填参数变化时重置
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, accountId, target])

  // 账号列表异步到达：只有在没有预填、也没选中时才补第一个账号
  useEffect(() => {
    if (!open || accountId || selectedAccount) return
    const fallback = accounts[0]?.id
    if (fallback) setSelectedAccount(fallback)
  }, [open, accountId, selectedAccount, accounts])

  const job = controller.job
  const running = controller.isRunning
  const finished = job !== null && isTerminalJobStatus(job.status)
  const failed = finished && job.status !== 'done'
  const accountName =
    accounts.find((account) => account.id === selectedAccount)?.nickname || selectedAccount
  const jobError = failed && job ? describeSwitchJobError(job) : null

  const submit = () => {
    if (!selectedAccount || running) return
    controller.start({
      target: selectedTarget,
      accountId: selectedAccount,
      options: { restart, copySessions },
    })
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="切换账号"
      description="把当前账号写入所选客户端的登录态；同一时刻只允许一个切号任务。"
      dismissible={!running}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={running} data-testid="switch-close">
            关闭
          </Button>
          <Button
            variant="primary"
            onClick={submit}
            loading={running}
            disabled={!selectedAccount || running || accounts.length === 0}
            data-testid="switch-submit"
          >
            {running ? '切换中…' : '开始切换'}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        {accounts.length === 0 ? (
          <p className="text-xs text-amber-600 dark:text-amber-400">
            还没有账号：先到「账号」页扫码登录后再切号。
          </p>
        ) : null}

        <label className="block text-xs text-slate-500 dark:text-slate-400">
          账号
          <select
            value={selectedAccount}
            onChange={(event) => setSelectedAccount(event.target.value)}
            aria-label="选择要切换的账号"
            data-testid="switch-account"
            className={`mt-1 ${SELECT_CLASSES}`}
          >
            {accounts.map((account) => (
              <option key={account.id} value={account.id}>
                {account.nickname || account.id}（{account.variant === 'cn' ? '国内版' : '国际版'}）
              </option>
            ))}
          </select>
        </label>

        <label className="block text-xs text-slate-500 dark:text-slate-400">
          目标客户端
          <select
            value={selectedTarget}
            onChange={(event) => setSelectedTarget(event.target.value as SwitchTarget)}
            aria-label="选择切换目标"
            data-testid="switch-target"
            className={`mt-1 ${SELECT_CLASSES}`}
          >
            {TARGET_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {TARGET_LABEL[option]}
              </option>
            ))}
          </select>
        </label>

        <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
          <div className="min-w-0">
            <div className="text-sm text-slate-700 dark:text-slate-200">切换后重启客户端</div>
            <div className="text-[11px] text-slate-500 dark:text-slate-400">
              关闭时只写登录态文件，需要手动重启客户端才生效
            </div>
          </div>
          <Switch checked={restart} onChange={setRestart} label="切换后重启客户端" testId="switch-restart" />
        </div>

        <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
          <div className="min-w-0">
            <div className="text-sm text-slate-700 dark:text-slate-200">同时复制会话</div>
            <div className="text-[11px] text-slate-500 dark:text-slate-400">
              仅对支持会话的客户端生效；更多选项见「会话」页
            </div>
          </div>
          <Switch
            checked={copySessions}
            onChange={setCopySessions}
            label="同时复制会话"
            testId="switch-copy-sessions"
          />
        </div>

        {controller.startError ? (
          <p role="alert" data-testid="switch-error" className="text-xs text-rose-600 dark:text-rose-400">
            {controller.startError}
          </p>
        ) : null}

        {job ? (
          <div className="space-y-2">
            <JobProgressBanner
              job={job}
              ariaLabel="切号进度"
              runningLabel="正在切换"
              doneLabel="切号完成"
              testId="switch-job-banner"
            />
            {jobError ? (
              <p role="alert" data-testid="switch-job-error" className="text-xs text-rose-600 dark:text-rose-400">
                {jobError}
              </p>
            ) : null}
            {finished && job.status === 'done' ? (
              <p className="text-[11px] text-slate-500 dark:text-slate-400">
                已把 {accountName} 写入 {TARGET_LABEL[selectedTarget]}；若关闭了自动重启，请手动重启客户端。
              </p>
            ) : null}
          </div>
        ) : null}

        {running ? (
          <p className="flex items-center gap-1.5 text-[11px] text-amber-600 dark:text-amber-400">
            <IconAlert className="h-3.5 w-3.5" />
            切号进行中，完成前不能再次提交
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}
