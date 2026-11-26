import { isMockEnabled } from '../../lib/mock'
import { THEME_MODE_LABEL, useTheme } from '../../lib/theme'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { IconMenu, IconMoon, IconSun } from '../ui/icons'
import { ServiceStatus } from '../../features/system/ServiceStatus'

export interface TopBarProps {
  /** <md 的汉堡按钮；不传则只在桌面使用（测试/独立渲染）。 */
  onOpenNav?: () => void
  navOpen?: boolean
}

/** 顶栏：左侧服务状态，右侧 mock 标记与主题三态切换（浅色 → 夜晚 → 跟随系统）。 */
export function TopBar({ onOpenNav, navOpen = false }: TopBarProps) {
  const { mode, effective, cycle } = useTheme()
  const mock = isMockEnabled()
  const label = `主题：${THEME_MODE_LABEL[mode]}，点击切换`

  return (
    <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-slate-200 bg-white/80 px-4 backdrop-blur lg:px-6 dark:border-slate-800 dark:bg-slate-900/80">
      <div className="flex min-w-0 items-center gap-3">
        {onOpenNav ? (
          <button
            type="button"
            onClick={onOpenNav}
            aria-label="打开导航"
            aria-expanded={navOpen}
            data-testid="nav-open"
            className="grid size-9 shrink-0 place-items-center rounded-lg text-slate-500 transition-colors hover:bg-slate-100 hover:text-slate-900 md:hidden dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100"
          >
            <IconMenu />
          </button>
        ) : null}
        <ServiceStatus />
        {mock ? (
          <Badge tone="info" title="当前为 VITE_MOCK=1，数据来自前端内置样例">
            MOCK
          </Badge>
        ) : null}
      </div>

      <div className="flex items-center gap-1">
        <Button
          variant="ghost"
          size="sm"
          onClick={cycle}
          aria-label={label}
          title={label}
          data-testid="theme-toggle"
          data-theme-mode={mode}
          data-theme-effective={effective}
        >
          {effective === 'night' ? <IconSun /> : <IconMoon />}
          <span className="hidden sm:inline">{THEME_MODE_LABEL[mode]}</span>
        </Button>
      </div>
    </header>
  )
}
