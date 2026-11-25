import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { cn } from '../../lib/cn'
import { IconAlert, IconCheck, IconClose } from './icons'

type Tone = 'success' | 'error' | 'info'

interface ToastItem {
  id: number
  message: string
  tone: Tone
}

interface ToastApi {
  push: (message: string, tone?: Tone) => void
}

const ToastContext = createContext<ToastApi | null>(null)

const TONE_CLASSES: Record<Tone, string> = {
  success:
    'border-emerald-200 bg-white text-emerald-800 dark:border-emerald-500/30 dark:bg-slate-900 dark:text-emerald-200',
  error:
    'border-rose-200 bg-white text-rose-800 dark:border-rose-500/30 dark:bg-slate-900 dark:text-rose-200',
  info: 'border-slate-200 bg-white text-slate-800 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100',
}

const TOAST_TTL_MS = 4_000

/** 极简提示条：操作成功/失败给一句话反馈，不引入第三方 toast 库。 */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([])
  const seqRef = useRef(0)
  const timersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set())

  const dismiss = useCallback((id: number) => {
    setItems((current) => current.filter((item) => item.id !== id))
  }, [])

  const push = useCallback(
    (message: string, tone: Tone = 'info') => {
      seqRef.current += 1
      const id = seqRef.current
      setItems((current) => [...current.slice(-2), { id, message, tone }])
      const timer = setTimeout(() => {
        timersRef.current.delete(timer)
        dismiss(id)
      }, TOAST_TTL_MS)
      timersRef.current.add(timer)
    },
    [dismiss],
  )

  useEffect(() => {
    const timers = timersRef.current
    return () => {
      for (const timer of timers) clearTimeout(timer)
      timers.clear()
    }
  }, [])

  const value = useMemo<ToastApi>(() => ({ push }), [push])

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        className="pointer-events-none fixed inset-x-0 bottom-4 z-[60] flex flex-col items-center gap-2 px-4 sm:items-end sm:pr-6"
        role="status"
        aria-live="polite"
      >
        {items.map((item) => (
          <div
            key={item.id}
            className={cn(
              'pointer-events-auto flex w-full max-w-sm items-start gap-2 rounded-xl border px-3.5 py-2.5 text-sm shadow-lg',
              TONE_CLASSES[item.tone],
            )}
          >
            <span className="mt-0.5 shrink-0">
              {item.tone === 'success' ? (
                <IconCheck className="h-4 w-4" />
              ) : item.tone === 'error' ? (
                <IconAlert className="h-4 w-4" />
              ) : null}
            </span>
            <span className="min-w-0 flex-1 break-words">{item.message}</span>
            <button
              type="button"
              aria-label="关闭提示"
              className="mt-0.5 shrink-0 text-slate-400 transition-colors hover:text-slate-600 dark:hover:text-slate-200"
              onClick={() => dismiss(item.id)}
            >
              <IconClose className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  )
}

export function useToast(): ToastApi {
  const context = useContext(ToastContext)
  if (!context) throw new Error('useToast 必须在 ToastProvider 内使用')
  return context
}
