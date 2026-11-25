import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import {
  THEME_MODE_LABEL,
  applyEffectiveTheme,
  nextMode,
  readStoredMode,
  resolveEffectiveTheme,
  systemPrefersNight,
  useTheme,
} from './theme'

interface MediaStub {
  setMatches: (next: boolean) => void
}

/** 可控的 matchMedia：记录监听器，方便模拟系统深浅色变化。 */
function stubMatchMedia(initialMatches: boolean): MediaStub {
  const listeners = new Set<(event: MediaQueryListEvent) => void>()
  const media = {
    matches: initialMatches,
    media: '(prefers-color-scheme: dark)',
    onchange: null,
    addEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.add(listener)
    },
    removeEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.delete(listener)
    },
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  }

  vi.stubGlobal('matchMedia', vi.fn(() => media))

  return {
    setMatches(next: boolean) {
      media.matches = next
      for (const listener of listeners) {
        listener({ matches: next } as MediaQueryListEvent)
      }
    },
  }
}

describe('readStoredMode', () => {
  it('没有存储时默认跟随系统', () => {
    expect(readStoredMode()).toBe('system')
  })

  it('读取三态值', () => {
    localStorage.setItem('ofa.theme', 'light')
    expect(readStoredMode()).toBe('light')
    localStorage.setItem('ofa.theme', 'night')
    expect(readStoredMode()).toBe('night')
    localStorage.setItem('ofa.theme', 'system')
    expect(readStoredMode()).toBe('system')
  })

  it('旧版 light/dark 两态里的 dark 迁移为 night', () => {
    localStorage.setItem('ofa.theme', 'dark')
    expect(readStoredMode()).toBe('night')
  })

  it('非法值回落到 system', () => {
    localStorage.setItem('ofa.theme', 'sunset')
    expect(readStoredMode()).toBe('system')
  })
})

describe('resolveEffectiveTheme', () => {
  it('显式模式直接返回自身', () => {
    expect(resolveEffectiveTheme('light')).toBe('light')
    expect(resolveEffectiveTheme('night')).toBe('night')
  })

  it('system 跟随系统偏好', () => {
    stubMatchMedia(true)
    expect(systemPrefersNight()).toBe(true)
    expect(resolveEffectiveTheme('system')).toBe('night')

    stubMatchMedia(false)
    expect(systemPrefersNight()).toBe(false)
    expect(resolveEffectiveTheme('system')).toBe('light')
  })
})

describe('applyEffectiveTheme', () => {
  it('夜晚态加 .night 并设置 color-scheme', () => {
    applyEffectiveTheme('night')
    expect(document.documentElement.classList.contains('night')).toBe(true)
    expect(document.documentElement.style.colorScheme).toBe('dark')
  })

  it('浅色态移除 .night', () => {
    applyEffectiveTheme('night')
    applyEffectiveTheme('light')
    expect(document.documentElement.classList.contains('night')).toBe(false)
    expect(document.documentElement.style.colorScheme).toBe('light')
  })
})

describe('nextMode', () => {
  it('按 浅色 → 夜晚 → 跟随系统 循环', () => {
    expect(nextMode('light')).toBe('night')
    expect(nextMode('night')).toBe('system')
    expect(nextMode('system')).toBe('light')
  })

  it('三态都有中文标签', () => {
    expect(THEME_MODE_LABEL.light).toBe('浅色')
    expect(THEME_MODE_LABEL.night).toBe('夜晚')
    expect(THEME_MODE_LABEL.system).toBe('跟随系统')
  })
})

describe('useTheme', () => {
  it('切换模式会持久化并立即生效', () => {
    stubMatchMedia(false)
    const { result } = renderHook(() => useTheme())
    expect(result.current.mode).toBe('system')

    act(() => result.current.setMode('night'))
    expect(result.current.effective).toBe('night')
    expect(localStorage.getItem('ofa.theme')).toBe('night')
    expect(document.documentElement.classList.contains('night')).toBe(true)

    act(() => result.current.setMode('light'))
    expect(result.current.effective).toBe('light')
    expect(localStorage.getItem('ofa.theme')).toBe('light')
    expect(document.documentElement.classList.contains('night')).toBe(false)
  })

  it('重新挂载时沿用已保存的偏好（无闪烁的前提）', () => {
    localStorage.setItem('ofa.theme', 'night')
    stubMatchMedia(false)
    const { result } = renderHook(() => useTheme())
    expect(result.current.mode).toBe('night')
    expect(result.current.effective).toBe('night')
    expect(document.documentElement.classList.contains('night')).toBe(true)
  })

  it('system 模式跟随系统变化实时切换', () => {
    const media = stubMatchMedia(true)
    const { result } = renderHook(() => useTheme())

    act(() => result.current.setMode('system'))
    expect(result.current.effective).toBe('night')

    act(() => media.setMatches(false))
    expect(result.current.effective).toBe('light')
    expect(document.documentElement.classList.contains('night')).toBe(false)

    act(() => media.setMatches(true))
    expect(result.current.effective).toBe('night')
  })

  it('cycle 依次切换三态', () => {
    stubMatchMedia(false)
    const { result } = renderHook(() => useTheme())

    act(() => result.current.setMode('light'))
    act(() => result.current.cycle())
    expect(result.current.mode).toBe('night')
    act(() => result.current.cycle())
    expect(result.current.mode).toBe('system')
    act(() => result.current.cycle())
    expect(result.current.mode).toBe('light')
  })
})
