import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach, beforeEach } from 'vitest'
import { __resetThemeStore } from '../lib/theme'

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  __resetThemeStore()
})

afterEach(() => {
  cleanup()
})

// jsdom 不实现 matchMedia，主题判断需要一个最小桩
if (!window.matchMedia) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  })
}

// @tanstack/react-virtual 依赖 ResizeObserver；jsdom 没有，给个空实现避免渲染崩溃
if (!('ResizeObserver' in window)) {
  class ResizeObserverStub {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  }
  Object.defineProperty(window, 'ResizeObserver', { writable: true, value: ResizeObserverStub })
}
