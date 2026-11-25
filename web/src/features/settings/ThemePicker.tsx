import { cn } from '../../lib/cn'
import { THEME_MODE_HINT, THEME_MODE_LABEL, THEME_MODES, type ThemeMode } from '../../lib/theme'

export interface ThemePickerProps {
  mode: ThemeMode
  onChange: (mode: ThemeMode) => void
}

/**
 * 主题三态选择：原生 radio（键盘方向键/空格可用）+ peer 样式。
 * 与顶栏图标共享同一份状态（lib/theme.ts）。
 */
export function ThemePicker({ mode, onChange }: ThemePickerProps) {
  return (
    <div>
      <div
        role="radiogroup"
        aria-label="外观主题"
        className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5 dark:border-slate-800 dark:bg-slate-900"
      >
        {THEME_MODES.map((option) => (
          <label key={option} className="relative">
            <input
              type="radio"
              name="ofa-theme"
              value={option}
              checked={mode === option}
              onChange={() => onChange(option)}
              data-testid={`theme-option-${option}`}
              className="peer sr-only"
            />
            <span
              className={cn(
                'block cursor-pointer rounded-md px-3 py-1.5 text-xs font-medium transition-colors',
                'text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100',
                'peer-checked:bg-indigo-600 peer-checked:text-white peer-checked:hover:text-white',
                'peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-indigo-500',
              )}
            >
              {THEME_MODE_LABEL[option]}
            </span>
          </label>
        ))}
      </div>
      <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">{THEME_MODE_HINT[mode]}</p>
    </div>
  )
}
