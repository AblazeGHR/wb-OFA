import { NavLink } from 'react-router-dom'
import { cn } from '../../lib/cn'
import { Badge } from '../ui/Badge'
import { NAV_ITEMS } from './nav'

/** 左侧导航：窄屏收成图标条，宽屏展开完整标签。 */
export function Sidebar() {
  return (
    <aside className="flex w-14 shrink-0 flex-col border-r border-slate-200 bg-white md:w-56 dark:border-slate-800 dark:bg-slate-900">
      <div className="flex h-14 items-center gap-2.5 border-b border-slate-200 px-3 md:px-4 dark:border-slate-800">
        <div
          aria-hidden="true"
          className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-indigo-600 text-sm font-bold text-white"
        >
          O
        </div>
        <div className="hidden min-w-0 md:block">
          <div className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">
            OFA
          </div>
          <div className="truncate text-[11px] text-slate-500 dark:text-slate-400">
            One-For-All
          </div>
        </div>
      </div>

      <nav aria-label="主导航" className="flex-1 space-y-1 overflow-y-auto p-2">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon
          return (
            <NavLink
              key={item.to}
              to={item.to}
              title={item.label}
              className={({ isActive }) =>
                cn(
                  'group flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm transition-colors',
                  'justify-center md:justify-start',
                  isActive
                    ? 'bg-indigo-50 font-medium text-indigo-700 dark:bg-indigo-500/10 dark:text-indigo-300'
                    : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800',
                )
              }
            >
              <Icon className="h-[18px] w-[18px] shrink-0" />
              <span className="hidden min-w-0 flex-1 truncate md:inline">{item.label}</span>
              {item.milestone ? (
                <Badge tone="neutral" className="hidden md:inline-flex" title="该页面在后续里程碑提供">
                  {item.milestone}
                </Badge>
              ) : null}
            </NavLink>
          )
        })}
      </nav>

      <div className="hidden border-t border-slate-200 px-3 py-3 text-[11px] leading-relaxed text-slate-400 md:block dark:border-slate-800 dark:text-slate-500">
        <div>M1/M2 · 账号与任务</div>
        <div>单机 · 仅本机访问</div>
      </div>
    </aside>
  )
}
