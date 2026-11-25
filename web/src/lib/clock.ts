import { useSyncExternalStore } from 'react'

/**
 * 单例秒级时钟。
 *
 * 列表里可能有上百行同时显示“N 秒前”，每行各起一个 setInterval 会浪费主线程；
 * 这里用一个共享定时器 + useSyncExternalStore，所有订阅者拿到同一时间戳。
 */
let currentNow = Date.now()
let timerId: ReturnType<typeof setInterval> | null = null
const listeners = new Set<() => void>()

function notify(): void {
  currentNow = Date.now()
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) {
    currentNow = Date.now()
    timerId = setInterval(notify, 1000)
  }
  listeners.add(listener)

  return () => {
    listeners.delete(listener)
    if (listeners.size === 0 && timerId !== null) {
      clearInterval(timerId)
      timerId = null
    }
  }
}

function getSnapshot(): number {
  return currentNow
}

/** 返回当前毫秒时间戳，每秒更新一次。 */
export function useNow(): number {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
}
