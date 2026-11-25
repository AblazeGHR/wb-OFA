import type { BadgeProps } from '../../app/ui/Badge'
import type { CheckinKind, CheckinLogStatus } from '../../lib/types'

export const CHECKIN_KIND_LABEL: Record<CheckinKind, string> = {
  checkin: '签到',
  travel: '出行',
  active: '活跃',
  keepalive: '保活',
}

/** 筛选项顺序：先签到，其余按调度频率。 */
export const CHECKIN_KIND_OPTIONS: CheckinKind[] = ['checkin', 'active', 'keepalive', 'travel']

export const CHECKIN_STATUS_LABEL: Record<CheckinLogStatus, string> = {
  ok: '成功',
  already: '已执行',
  failed: '失败',
  skipped: '跳过',
}

export function checkinStatusTone(status: CheckinLogStatus): NonNullable<BadgeProps['tone']> {
  switch (status) {
    case 'ok':
      return 'success'
    case 'already':
      return 'info'
    case 'failed':
      return 'danger'
    case 'skipped':
      return 'warning'
    default:
      return 'neutral'
  }
}
