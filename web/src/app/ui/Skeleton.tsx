import { cn } from '../../lib/cn'

export function Skeleton({ className }: { className?: string }) {
  return (
    <div
      aria-hidden="true"
      className={cn('animate-pulse rounded-md bg-slate-200/80 dark:bg-slate-800/80', className)}
    />
  )
}

/** 账号卡片骨架屏：首屏与列表请求期间占位，避免布局跳动。 */
export function AccountsSkeleton({ count = 3 }: { count?: number }) {
  return (
    <div
      className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3"
      aria-busy="true"
      aria-label="正在载入账号"
    >
      {Array.from({ length: count }).map((_, index) => (
        <div
          key={index}
          className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
        >
          <div className="flex items-center gap-3">
            <Skeleton className="h-9 w-9 rounded-full" />
            <div className="flex-1 space-y-2">
              <Skeleton className="h-3.5 w-24" />
              <Skeleton className="h-3 w-16" />
            </div>
          </div>
          <Skeleton className="mt-4 h-2 w-full" />
          <div className="mt-4 grid grid-cols-2 gap-3">
            <Skeleton className="h-8" />
            <Skeleton className="h-8" />
          </div>
        </div>
      ))}
    </div>
  )
}

/** 路由切换骨架，配合 React.lazy 使用。 */
export function PageSkeleton() {
  return (
    <div className="space-y-4" aria-busy="true" aria-label="页面载入中">
      <Skeleton className="h-7 w-40" />
      <Skeleton className="h-4 w-64" />
      <AccountsSkeleton count={2} />
    </div>
  )
}
