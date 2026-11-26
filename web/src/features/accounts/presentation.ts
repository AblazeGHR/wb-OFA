import type { Account, AccountStatus, CreditPackage, Credits } from '../../lib/types'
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

export type PackageExpiryState = 'expired' | 'expiring' | 'active'

const EXPIRING_WINDOW_MS = 7 * 86_400_000

function expireAtMs(expireAt: string | null | undefined): number | null {
  if (!expireAt) return null
  const value = new Date(expireAt).getTime()
  return Number.isNaN(value) ? null : value
}

/** 字符串枚举才可信；数字状态码（0/3 等）不映射，避免把正常包误判成已过期。 */
function normalizedPackageStatus(value: CreditPackage['status']): string {
  return value === null || value === undefined ? '' : String(value).toLowerCase()
}

/** 后端的布尔标记优先；没有标记时才看字符串枚举，最后才按 expireAt 推导。 */
export function packageExpiryState(pkg: CreditPackage, nowMs: number): PackageExpiryState {
  if (pkg.expired === true) return 'expired'
  if (pkg.expiringSoon === true) return 'expiring'
  const status = normalizedPackageStatus(pkg.status)
  if (status === 'expired' || status === 'depleted') return 'expired'
  if (status === 'expiring' || status === 'expiring_soon') return 'expiring'
  const expireAt = expireAtMs(pkg.expireAt)
  if (expireAt === null) return 'active'
  if (expireAt <= nowMs) return 'expired'
  if (expireAt - nowMs <= EXPIRING_WINDOW_MS) return 'expiring'
  return 'active'
}

/** 按到期时间升序（长期有效排最后）；同到期时间保持后端顺序。 */
export function sortedCreditPackages(credits: Credits | null): CreditPackage[] {
  return (credits?.packages ?? [])
    .map((pkg, index) => ({ pkg, index }))
    .sort((left, right) => {
      const leftExpire = expireAtMs(left.pkg.expireAt) ?? Number.POSITIVE_INFINITY
      const rightExpire = expireAtMs(right.pkg.expireAt) ?? Number.POSITIVE_INFINITY
      return leftExpire === rightExpire ? left.index - right.index : leftExpire - rightExpire
    })
    .map(({ pkg }) => pkg)
}

/** 已用积分：优先后端 used，缺失时按 capacity - remaining 兜底。 */
export function packageUsed(pkg: CreditPackage): number {
  if (typeof pkg.used === 'number' && Number.isFinite(pkg.used)) {
    return Math.max(0, pkg.used)
  }
  if (!Number.isFinite(pkg.capacity) || !Number.isFinite(pkg.remaining)) return 0
  return Math.max(0, pkg.capacity - pkg.remaining)
}

/** 积分包进度：remaining / capacity，夹在 0..100。 */
export function packagePercent(pkg: CreditPackage): number {
  if (!Number.isFinite(pkg.capacity) || pkg.capacity <= 0) return 0
  const ratio = (pkg.remaining / pkg.capacity) * 100
  return Math.max(0, Math.min(100, ratio))
}
