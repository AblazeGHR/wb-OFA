import { useCallback, useEffect, useSyncExternalStore } from 'react'

export type ThemeMode = 'light' | 'night' | 'system'
export type EffectiveTheme = 'light' | 'night'

/** 与 index.html 首帧内联脚本共用同一个键；改键名要同步改那里。 */
const STORAGE_KEY = 'ofa.theme'
const NIGHT_QUERY = '(prefers-color-scheme: dark)'

export const THEME_MODES: ThemeMode[] = ['light', 'night', 'system']

export const THEME_MODE_LABEL: Record<ThemeMode, string> = {
  light: '浅色',
  night: '夜晚',
  system: '跟随系统',
}

export const THEME_MODE_HINT: Record<ThemeMode, string> = {
  light: '始终使用浅色界面',
  night: '始终使用低亮度的夜晚配色',
  system: '跟随系统深浅色自动切换',
}

/** 读取持久化偏好；历史值 'dark' 迁移为 'night'，非法值回落到 system。 */
export function readStoredMode(): ThemeMode {
  try {
    const value = localStorage.getItem(STORAGE_KEY)
    if (value === 'light' || value === 'night' || value === 'system') return value
    if (value === 'dark') return 'night'
  } catch {
    /* 隐私模式下 localStorage 不可用，按默认处理 */
  }
  return 'system'
}

export function systemPrefersNight(): boolean {
  try {
    return window.matchMedia(NIGHT_QUERY).matches
  } catch {
    return false
  }
}

/** 三种模式落到实际生效的两态。 */
export function resolveEffectiveTheme(mode: ThemeMode): EffectiveTheme {
  if (mode === 'system') return systemPrefersNight() ? 'night' : 'light'
  return mode
}

/**
 * 把生效主题写到 <html>：`night` class 驱动 Tailwind 的 dark 变体，
 * color-scheme 让原生控件/滚动条也跟着走。
 */
export function applyEffectiveTheme(effective: EffectiveTheme): void {
  const root = document.documentElement
  root.classList.toggle('night', effective === 'night')
  root.style.colorScheme = effective === 'night' ? 'dark' : 'light'
}

export function persistMode(mode: ThemeMode): void {
  try {
    localStorage.setItem(STORAGE_KEY, mode)
  } catch {
    /* 存不下就只在本次会话生效 */
  }
}

/** 顶栏图标按 浅色 → 夜晚 → 跟随系统 循环。 */
export function nextMode(mode: ThemeMode): ThemeMode {
  if (mode === 'light') return 'night'
  if (mode === 'night') return 'system'
  return 'light'
}

/* ------------------------------------------------------------------ *
 * 模块级共享状态：顶栏与设置页必须看到同一个 mode，否则切换后选中态会不同步。
 * 首帧由 index.html 内联脚本应用，这里只维护后续变化。
 * TODO(后端 ui 段): settings 支持 ui 段后把偏好迁移到服务端，localStorage 仅作首帧缓存。
 * ------------------------------------------------------------------ */

interface ThemeSnapshot {
  mode: ThemeMode
  effective: EffectiveTheme
}

let currentMode: ThemeMode | null = null
let snapshot: ThemeSnapshot | null = null
const listeners = new Set<() => void>()

/** 快照包含 mode 与 effective：系统深浅色变化时 effective 变化也能触发重渲染。 */
function getSnapshot(): ThemeSnapshot {
  if (snapshot === null) {
    const mode = currentMode ?? readStoredMode()
    currentMode = mode
    snapshot = { mode, effective: resolveEffectiveTheme(mode) }
  }
  return snapshot
}

function emit(): void {
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function applyAndNotify(mode: ThemeMode): void {
  currentMode = mode
  snapshot = { mode, effective: resolveEffectiveTheme(mode) }
  applyEffectiveTheme(snapshot.effective)
  emit()
}

function commitMode(mode: ThemeMode): void {
  persistMode(mode)
  applyAndNotify(mode)
}

/** 仅测试用：清空模块级缓存，避免用例之间互相影响。 */
export function __resetThemeStore(): void {
  currentMode = null
  snapshot = null
  listeners.clear()
}

export interface ThemeController {
  mode: ThemeMode
  effective: EffectiveTheme
  setMode: (mode: ThemeMode) => void
  cycle: () => void
}

export function useTheme(): ThemeController {
  const { mode, effective } = useSyncExternalStore(subscribe, getSnapshot, getSnapshot)

  // 跟随系统：系统深浅色变化时实时切换
  useEffect(() => {
    if (mode !== 'system') return
    let media: MediaQueryList | null = null
    try {
      media = window.matchMedia(NIGHT_QUERY)
    } catch {
      return
    }

    const onChange = () => applyAndNotify('system')
    onChange()
    media.addEventListener('change', onChange)
    return () => media?.removeEventListener('change', onChange)
  }, [mode])

  // 内联脚本万一没跑（隐私模式、CSP 等），挂载时补一次
  useEffect(() => {
    applyEffectiveTheme(getSnapshot().effective)
  }, [])

  // 多标签页同步
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key !== null && event.key !== STORAGE_KEY) return
      currentMode = readStoredMode()
      applyAndNotify(currentMode)
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])

  const setMode = useCallback((next: ThemeMode) => {
    commitMode(next)
  }, [])

  const cycle = useCallback(() => {
    commitMode(nextMode(getSnapshot().mode))
  }, [])

  return { mode, effective, setMode, cycle }
}
