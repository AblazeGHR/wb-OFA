import { NavLink } from 'react-router-dom'
import { cn } from '../../lib/cn'
import { IconClose } from '../ui/icons'
import { NAV_ITEMS } from './nav'

function Brand() {
  return (
    <>
      <div
        aria-hidden="true"
        className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-indigo-600 text-sm font-bold text-white"
      >
        O
      </div>
      <div className="min-w-0">
        <div className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">OFA</div>
        <div className="truncate text-[11px] text-slate-500 dark:text-slate-400">One-For-All</div>
      </div>
    </>
  )
}

function NavItems({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <>
      {NAV_ITEMS.map((item) => {
        const Icon = item.icon
        return (
          <NavLink
            key={item.to}
            to={item.to}
            title={item.label}
            onClick={onNavigate}
            className={({ isActive }) =>
              cn(
                'flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm transition-colors',
                isActive
                  ? 'bg-indigo-50 font-medium text-indigo-700 dark:bg-indigo-500/10 dark:text-indigo-300'
                  : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800',
              )
            }
          >
            <Icon className="h-[18px] w-[18px] shrink-0" />
            <span className="min-w-0 flex-1 truncate">{item.label}</span>
          </NavLink>
        )
      })}
    </>
  )
}

export interface SidebarProps {
  /** <md 抽屉是否展开；桌面始终展示固定侧栏。 */
  mobileOpen?: boolean
  onClose?: () => void
}

/**
 * 导航：
 * - ≥md：固定侧栏，完整标签；
 * - <md：默认隐藏，汉堡按钮打开抽屉（遮罩 + 带文字的侧栏），Esc/路由切换由 AppShell 关闭。
 */
export function Sidebar({ mobileOpen = false, onClose }: SidebarProps) {
  return (
    <>
      <aside className="hidden w-56 shrink-0 flex-col border-r border-slate-200 bg-white md:flex dark:border-slate-800 dark:bg-slate-900">
        <div className="flex h-14 items-center gap-2.5 border-b border-slate-200 px-4 dark:border-slate-800">
          <Brand />
        </div>

        <nav aria-label="主导航" className="flex-1 space-y-1 overflow-y-auto p-2">
          <NavItems />
        </nav>

        <div className="border-t border-slate-200 px-3 py-3 text-[11px] leading-relaxed text-slate-400 dark:border-slate-800 dark:text-slate-500">
          <div>M1/M2 · 账号与任务</div>
          <div>单机 · 仅本机访问</div>
        </div>
      </aside>

      {mobileOpen ? (
        <div
          className="fixed inset-0 z-50 md:hidden"
          role="dialog"
          aria-modal="true"
          aria-label="主导航"
          data-testid="mobile-nav-drawer"
        >
          <div
            className="absolute inset-0 bg-slate-950/45 backdrop-blur-[2px]"
            aria-hidden="true"
            onClick={onClose}
            data-testid="mobile-nav-overlay"
          />
          <aside className="relative flex h-full w-64 max-w-[85vw] flex-col border-r border-slate-200 bg-white shadow-2xl dark:border-slate-800 dark:bg-slate-900">
            <div className="flex h-14 items-center gap-2.5 border-b border-slate-200 px-3 dark:border-slate-800">
              <Brand />
              <button
                type="button"
                onClick={onClose}
                aria-label="关闭导航"
                data-testid="nav-close"
                className="ml-auto grid size-8 place-items-center rounded-lg text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
              >
                <IconClose />
              </button>
            </div>

            <nav aria-label="主导航" className="flex-1 space-y-1 overflow-y-auto p-2">
              <NavItems onNavigate={onClose} />
            </nav>

            <div className="border-t border-slate-200 px-3 py-3 text-[11px] leading-relaxed text-slate-400 dark:border-slate-800 dark:text-slate-500">
              <div>M1/M2 · 账号与任务</div>
              <div>单机 · 仅本机访问</div>
            </div>
          </aside>
        </div>
      ) : null}
    </>
  )
}
