import { Badge } from '../ui/Badge'
import { IconClock } from '../ui/icons'

export interface PlaceholderPageProps {
  title: string
  milestone: 'M3'
  summary: string
  /** 计划中的能力清单，来自 API 契约对应章节。 */
  points: string[]
}

/**
 * 占位页：M1 只落地账号能力，网关/日志/统计/设置在后续里程碑提供。
 * 明确写出“未实现”，避免用户误以为功能损坏。
 */
export function PlaceholderPage({ title, milestone, summary, points }: PlaceholderPageProps) {
  return (
    <div className="mx-auto max-w-2xl">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">{title}</h1>
        <Badge tone="warning">
          <IconClock className="h-3 w-3" />
          {milestone} 计划中
        </Badge>
      </div>

      <p className="mt-2 text-sm leading-relaxed text-slate-600 dark:text-slate-300">{summary}</p>

      <div className="mt-6 rounded-2xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
          该页面在 M1 不实现
        </h2>
        <p className="mt-1 text-xs leading-relaxed text-slate-500 dark:text-slate-400">
          当前里程碑只做账号库、扫码登录与积分查询。导航保留入口，避免 M3 上线时结构大改。
        </p>
        <ul className="mt-4 space-y-2 text-xs text-slate-600 dark:text-slate-300">
          {points.map((point) => (
            <li key={point} className="flex gap-2">
              <span
                aria-hidden="true"
                className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-slate-400 dark:bg-slate-500"
              />
              <span className="min-w-0">{point}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}
