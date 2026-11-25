import { useTheme } from '../../lib/theme'
import { isMockEnabled } from '../../lib/mock'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { IconMoon, IconSun } from '../ui/icons'
import { ServiceStatus } from '../../features/system/ServiceStatus'

/** 顶栏：左侧服务状态，右侧 mock 标记与深浅色切换。 */
export function TopBar() {
  const { theme, toggle } = useTheme()
  const mock = isMockEnabled()

  return (
    <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-slate-200 bg-white/80 px-4 backdrop-blur lg:px-6 dark:border-slate-800 dark:bg-slate-900/80">
      <div className="flex min-w-0 items-center gap-3">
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
          onClick={toggle}
          aria-label={theme === 'dark' ? '切换到浅色主题' : '切换到深色主题'}
          title={theme === 'dark' ? '切换到浅色主题' : '切换到深色主题'}
        >
          {theme === 'dark' ? <IconSun /> : <IconMoon />}
        </Button>
      </div>
    </header>
  )
}
