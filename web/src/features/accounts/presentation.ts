import type { Account, AccountStatus } from '../../lib/types'
import type { BadgeProps } from '../../app/ui/Badge'

export function statusTone(status: AccountStatus): NonNullable<BadgeProps['tone']> {
  switch (status) {
    case 'active':
      return 'success'
    case 'expired':
      return 'danger'
    case 'need_relogin':
      return 'warning'
    default:
      return 'neutral'
  }
}

/** 昵称首字符做头像；没有昵称时退回 variant 首字母。 */
export function accountInitials(account: Account): string {
  const source = account.nickname.trim() || (account.variant === 'cn' ? 'C' : 'A')
  return source.slice(0, 1).toUpperCase()
}
