import { cn } from '../../lib/cn'

export interface SwitchProps {
  checked: boolean
  onChange: (next: boolean) => void
  /** 无障碍名称，通常是「签到」「保活」这类组名。 */
  label: string
  disabled?: boolean
  testId?: string
}

/** 受控开关：原生 button + role="switch"，空格/回车可用。 */
export function Switch({ checked, onChange, label, disabled = false, testId }: SwitchProps) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      data-testid={testId}
      onClick={() => onChange(!checked)}
      className={cn(
        'relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors',
        'disabled:cursor-not-allowed disabled:opacity-50',
        checked ? 'bg-indigo-600' : 'bg-slate-300 dark:bg-slate-700',
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          'inline-block h-4 w-4 rounded-full bg-white shadow transition-transform',
          checked ? 'translate-x-6' : 'translate-x-1',
        )}
      />
    </button>
  )
}
