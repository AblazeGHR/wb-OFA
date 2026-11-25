import { Suspense } from 'react'
import { Outlet } from 'react-router-dom'
import { PageSkeleton } from '../ui/Skeleton'
import { Sidebar } from './Sidebar'
import { TopBar } from './TopBar'

/** App Shell：左侧导航 + 顶栏状态 + 内容区；路由页面懒加载，壳不重建。 */
export function AppShell() {
  return (
    <div className="flex h-full min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar />
        <main className="min-w-0 flex-1 px-4 py-6 lg:px-6">
          <Suspense fallback={<PageSkeleton />}>
            <Outlet />
          </Suspense>
        </main>
      </div>
    </div>
  )
}
