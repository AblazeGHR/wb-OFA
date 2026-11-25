import { useEffect, useState } from 'react'

/** 页面当前是否可见；隐藏时暂停轮询，回到前台再恢复。 */
export function isPageVisible(): boolean {
  if (typeof document === 'undefined') return true
  return document.visibilityState !== 'hidden'
}

export function usePageVisible(): boolean {
  const [visible, setVisible] = useState<boolean>(() => isPageVisible())

  useEffect(() => {
    const onChange = () => setVisible(isPageVisible())
    document.addEventListener('visibilitychange', onChange)
    return () => document.removeEventListener('visibilitychange', onChange)
  }, [])

  return visible
}
