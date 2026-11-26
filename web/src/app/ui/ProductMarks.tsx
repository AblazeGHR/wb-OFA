import { useId } from 'react'
import { cn } from '../../lib/cn'
import workbuddyIcon from '../../assets/workbuddy-official-icon.png'
import codebuddyCnIdeIcon from '../../assets/codebuddy-cn-ide-icon.png'

/**
 * 客户端品牌标记（照搬 wb-switch `product-marks.tsx`）。
 *
 * 图标资源与其圆角/裁切比例直接复用上游实现，保证与「本机切换」参考产品
 * 视觉一致；颜色仍走 OFA 令牌，不引入 wb-switch 的主题。
 */
interface MarkProps {
  size?: number
  className?: string
}

/** WorkBuddy 官方应用图标（约 10% 透明边距，放大 118% 裁掉透明圈）。 */
export function WorkBuddyMark({ size = 32, className }: MarkProps) {
  return (
    <span
      aria-hidden
      className={cn('relative inline-flex shrink-0 overflow-hidden rounded-[22%]', className)}
      style={{ width: size, height: size }}
    >
      <img
        src={workbuddyIcon}
        alt=""
        className="absolute left-1/2 top-1/2 size-[118%] max-w-none -translate-x-1/2 -translate-y-1/2 object-cover"
      />
    </span>
  )
}

/** 档位角标：INTL 胶囊，标在官方图标右下角。 */
function IntlBadge({ size }: { size: number }) {
  const badge = Math.max(11, Math.round(size * 0.46))
  return (
    <span
      className="absolute -bottom-0.5 -right-0.5 inline-flex items-center justify-center rounded-full border border-white/25 bg-slate-950 px-[3px] font-semibold leading-none text-white dark:border-slate-600 dark:bg-slate-100 dark:text-slate-900"
      style={{ minWidth: badge, height: badge, fontSize: Math.max(6, Math.round(badge * 0.5)) }}
    >
      INTL
    </span>
  )
}

/** WorkBuddy 国际版标记。 */
export function WorkBuddyAiMark({ size = 32, className }: MarkProps) {
  return (
    <span
      aria-hidden
      className={cn('relative inline-flex shrink-0', className)}
      style={{ width: size, height: size }}
    >
      <WorkBuddyMark size={size} />
      <IntlBadge size={size} />
    </span>
  )
}

/** CodeBuddy CLI：深色圆角块 + 终端字形（与 wb-switch 同形）。 */
export function CodeBuddyMark({ size = 32, className }: MarkProps) {
  const icon = Math.max(10, Math.round(size))
  return (
    <span
      aria-hidden
      className={cn(
        'inline-flex shrink-0 items-center justify-center rounded-[22%] border border-white/10 bg-zinc-950 text-zinc-50 shadow-sm',
        className,
      )}
      style={{ width: size, height: size, fontSize: icon }}
    >
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.2"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="size-[1em]"
      >
        <path d="M4.4 7.4 10.4 12 4.4 16.6" />
        <path d="M13 16.6h7" />
      </svg>
    </span>
  )
}

/** CodeBuddy IDE 官方应用图标（四周约 9% 透明边距，放大 122% 裁掉）。 */
export function CodeBuddyCnIdeMark({ size = 32, className }: MarkProps) {
  return (
    <span
      aria-hidden
      className={cn('relative inline-flex shrink-0 overflow-hidden', className)}
      style={{ width: size, height: size }}
    >
      <img
        src={codebuddyCnIdeIcon}
        alt=""
        className="absolute left-1/2 top-1/2 size-[122%] max-w-none -translate-x-1/2 -translate-y-1/2 object-cover"
      />
    </span>
  )
}

/** CodeBuddy IDE 国际版标记。 */
export function CodeBuddyAiIdeMark({ size = 32, className }: MarkProps) {
  return (
    <span
      aria-hidden
      className={cn('relative inline-flex shrink-0', className)}
      style={{ width: size, height: size }}
    >
      <CodeBuddyCnIdeMark size={size} />
      <IntlBadge size={size} />
    </span>
  )
}

/**
 * VS Code 内 CodeBuddy 扩展标记：无底块，直接画扩展官方字形
 * （24×24 六边形 + S 形镂空，viewBox 裁到字形包围盒）。
 */
export function VscodeExtMark({ size = 32, className }: MarkProps) {
  return (
    <span
      aria-hidden
      className={cn('inline-flex shrink-0 items-center justify-center', className)}
      style={{ width: size, height: size }}
    >
      <svg viewBox="2.1 0.63 19.8 22.74" fill="none" className="size-full">
        <path
          fillRule="evenodd"
          clipRule="evenodd"
          fill="currentColor"
          d="M12.8186 0.927341C12.3127 0.632261 11.6872 0.632262 11.1814 0.927343L2.90588 5.75472C2.40677 6.04588 2.09985 6.58022 2.09985 7.15805V16.8419C2.09985 17.4198 2.40677 17.9541 2.90588 18.2453L11.1814 23.0727C11.6872 23.3677 12.3127 23.3677 12.8186 23.0727L21.0941 18.2453C21.5932 17.9541 21.9002 17.4198 21.9002 16.8419V7.15806C21.9002 6.58022 21.5932 6.04588 21.0941 5.75473L12.8186 0.927341ZM13.7284 15.7031C13.1528 14.8905 13.4369 13.7562 14.3275 13.3109L16.0465 12.4514C17.173 11.8881 17.2579 10.3127 16.1985 9.63167L8.81052 4.88228C8.43485 4.64078 8.00131 5.09426 8.25945 5.4587L10.2699 8.29701C10.8455 9.10954 10.5613 10.2439 9.67074 10.6892L7.95179 11.5487C6.82527 12.1119 6.74036 13.6873 7.79981 14.3684L15.1877 19.1178C15.5634 19.3593 15.997 18.9058 15.7388 18.5414L13.7284 15.7031Z"
        />
      </svg>
    </span>
  )
}

/** VS Code 插件国际版标记。 */
export function VscodeExtAiMark({ size = 32, className }: MarkProps) {
  return (
    <span
      aria-hidden
      className={cn('relative inline-flex shrink-0', className)}
      style={{ width: size, height: size }}
    >
      <VscodeExtMark size={size} />
      <IntlBadge size={size} />
    </span>
  )
}

/** JetBrains IDE 标记：黑底圆角块 + 品牌渐变斜条（简化官方字块）。 */
export function JetbrainsMark({ size = 32, className }: MarkProps) {
  const id = `jb-gradient-${useId().replace(/:/g, '')}`
  return (
    <span
      aria-hidden
      className={cn(
        'inline-flex shrink-0 items-center justify-center overflow-hidden rounded-[22%] border border-white/10 bg-zinc-950 shadow-sm',
        className,
      )}
      style={{ width: size, height: size }}
    >
      <svg viewBox="0 0 24 24" className="size-[72%]" fill="none">
        <defs>
          <linearGradient id={id} x1="12" y1="20" x2="20" y2="12" gradientUnits="userSpaceOnUse">
            <stop offset="0" stopColor="#EE318C" />
            <stop offset="0.5" stopColor="#FDB60D" />
            <stop offset="1" stopColor="#21D789" />
          </linearGradient>
        </defs>
        <rect x="12" y="12" width="10" height="10" fill={`url(#${id})`} />
        <rect x="2" y="2" width="7" height="3" fill="#EEEDFF" />
      </svg>
    </span>
  )
}
