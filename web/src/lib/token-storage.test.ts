import { beforeEach, describe, expect, it } from 'vitest'
import { getAdminToken, setAdminToken } from './api'

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
})

describe('管理端 token 存储', () => {
  it('写入 sessionStorage，不碰 localStorage', () => {
    setAdminToken('tok-session')

    expect(sessionStorage.getItem('ofa.adminToken')).toBe('tok-session')
    expect(localStorage.getItem('ofa.adminToken')).toBeNull()
    expect(getAdminToken()).toBe('tok-session')
  })

  it('旧的 localStorage 值不会自动迁移，也不会被读取', () => {
    localStorage.setItem('ofa.adminToken', 'legacy-token')

    expect(getAdminToken()).toBeNull()
    expect(sessionStorage.getItem('ofa.adminToken')).toBeNull()
  })

  it('传 null 清空', () => {
    setAdminToken('tok-session')
    setAdminToken(null)

    expect(getAdminToken()).toBeNull()
  })
})
