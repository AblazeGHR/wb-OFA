import { Suspense, useEffect, useState } from 'react'
import { Outlet, useLocation } from 'react-router-dom'
import { PageSkeleton } from '../ui/Skeleton'
import { Sidebar } from './Sidebar'
import { TopBar } from './TopBar'

/** App Shell：左侧导航 + 顶栏状态 + 内容区；<md 时导航收进抽屉。 */
export function AppShell() {
  const [navOpen, setNavOpen] = useState(false)
  const location = useLocation()

  // 路由切换自动关闭抽屉（点击链接后不需要再点一次遮罩）
  useEffect(() => {
    setNavOpen(false)
  }, [location.pathname])

  // Esc 关闭抽屉
  useEffect(() => {
    if (!navOpen) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setNavOpen(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [navOpen])

  return (
    <div className="flex h-full min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <Sidebar mobileOpen={navOpen} onClose={() => setNavOpen(false)} />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar onOpenNav={() => setNavOpen(true)} navOpen={navOpen} />
        <main className="min-w-0 flex-1 px-4 py-6 lg:px-6">
          <Suspense fallback={<PageSkeleton />}>
            <Outlet />
          </Suspense>
        </main>
      </div>
    </div>
  )
}
