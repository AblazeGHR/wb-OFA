import { describe, expect, it } from 'vitest'
import { ApiError, api } from './api'
import { mockRequests, resetMock } from './mock'
import type { RequestLogEntry } from './types'

function useMock(options: Parameters<typeof resetMock>[0] = {}) {
  resetMock({ enabled: true, latencyMs: 0, ...options })
}

describe('mock 网关密钥', () => {
  it('列表只给前缀，创建返回一次性明文且列表永不回显', async () => {
    useMock()

    const created = await api.createKey({ name: 'e2e', tokenQuota: 1_000 })
    expect(created.secret.startsWith('sk-ofa-')).toBe(true)
    expect(created.key.name).toBe('e2e')
    expect(created.key.tokenQuota).toBe(1_000)
    expect(created.key.remainingQuota).toBe(1_000)

    const list = await api.listKeys()
    expect(list.keys).toHaveLength(4)
    const keysJson = JSON.stringify(list)
    expect(keysJson).not.toContain('secret')
    expect(keysJson).not.toContain(created.secret)

    const detail = await api.getKey(created.key.id)
    expect(JSON.stringify(detail)).not.toContain(created.secret)
  })

  it('PATCH 接受限额字段，拒绝密钥材料字段（422 field）', async () => {
    useMock()

    const updated = await api.patchKey('key_mock_01', { disabled: true })
    expect(updated.disabled).toBe(true)

    await expect(
      api.patchKey('key_mock_01', { secret: 'sk-ofa-x' } as never),
    ).rejects.toMatchObject({ status: 422, code: 'invalid_request' })

    const patches = mockRequests().filter((request) => request.method === 'PATCH')
    expect(patches[0].body).toEqual({ disabled: true })
  })

  it('轮换生成新明文并更新前缀', async () => {
    useMock()

    const before = await api.listKeys()
    const rotated = await api.rotateKey('key_mock_01')
    expect(rotated.secret.startsWith('sk-ofa-')).toBe(true)
    expect(rotated.key.prefix).toBe(rotated.secret.slice(0, 8))
    expect(rotated.key.prefix).not.toBe(
      before.keys.find((key) => key.id === 'key_mock_01')?.prefix,
    )
  })

  it('删除后列表少一条，未知密钥 404', async () => {
    useMock()

    await api.deleteKey('key_mock_03')
    expect((await api.listKeys()).keys).toHaveLength(2)
    await expect(api.getKey('key_missing')).rejects.toMatchObject({
      status: 404,
      code: 'key_not_found',
    })
  })
})

describe('mock 网关日志', () => {
  it('keyset 分页：两页不重复且 nextCursor 收敛', async () => {
    useMock()

    const first = await api.listLogs({ limit: 50 })
    expect(first.logs).toHaveLength(50)
    expect(first.nextCursor).toBe(String(first.logs[49].id))

    const second = await api.listLogs({ limit: 50, cursor: first.nextCursor ?? undefined })
    expect(second.logs).toHaveLength(10)
    expect(second.nextCursor).toBeNull()

    const ids = new Set(first.logs.map((log) => log.id))
    expect(second.logs.every((log) => !ids.has(log.id))).toBe(true)
  })

  it('筛选支持 keyId/model/status 区间/protocol', async () => {
    useMock()

    const byStatus = await api.listLogs({ status: '4xx' })
    expect(byStatus.logs.length).toBeGreaterThan(0)
    expect(byStatus.logs.every((log) => (log.statusCode ?? 0) >= 400 && (log.statusCode ?? 0) < 500)).toBe(true)

    const byProtocol = await api.listLogs({ protocol: 'messages' })
    expect(byProtocol.logs.every((log) => log.protocol === 'messages')).toBe(true)

    const byKey = await api.listLogs({ keyId: 'key_mock_01' })
    expect(byKey.logs.every((log) => log.keyId === 'key_mock_01')).toBe(true)

    const byModel = await api.listLogs({ model: 'gpt-4o' })
    expect(byModel.logs.every((log) => log.model === 'gpt-4o')).toBe(true)
  })

  it('非法 status/protocol 返回 422', async () => {
    useMock()
    await expect(api.listLogs({ status: 'abc' })).rejects.toMatchObject({ status: 422 })
    await expect(api.listLogs({ protocol: 'grpc' as never })).rejects.toMatchObject({ status: 422 })
  })
})

describe('mock 统计与网关设置', () => {
  it('overview/daily/models/keys 都有契约字段', async () => {
    useMock()

    const overview = await api.statsOverview()
    expect(overview.today).toMatchObject({
      requests: expect.any(Number),
      tokens: expect.any(Number),
      errors: expect.any(Number),
      firstTokenMs: expect.objectContaining({ count: expect.any(Number) }),
    })

    const daily = await api.statsDaily(14)
    expect(daily.days).toHaveLength(14)
    expect(daily.from <= daily.to).toBe(true)

    const models = await api.statsModels()
    expect(models.models.length).toBeGreaterThan(0)
    expect(models.models[0].share).toBeGreaterThan(0)

    const keys = await api.statsKeys()
    expect(keys.keys.some((row) => row.keyId === null)).toBe(true)
  })

  it('网关设置部分更新，非法保留天数 422 且带 field', async () => {
    useMock()

    const before = await api.getGatewaySettings()
    expect(before.modelAliases).toEqual({ 'gpt-4o': 'hunyuan-large' })

    const updated = await api.updateGatewaySettings({ logRetentionDays: 30 })
    expect(updated.logRetentionDays).toBe(30)
    expect(updated.modelAliases).toEqual(before.modelAliases)

    const error = await api.updateGatewaySettings({ logRetentionDays: 400 }).catch((reason) => reason)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 422, code: 'invalid_request' })
    expect((error as ApiError).details?.field).toBe('logRetentionDays')
  })

  it('网关设置拒绝未知字段', async () => {
    useMock()
    await expect(
      api.updateGatewaySettings({ unknown: 1 } as never),
    ).rejects.toMatchObject({ status: 422 })
  })

  it('日志 mock 数据包含 403/429 以覆盖拒绝入账', async () => {
    useMock()
    const logs = await api.listLogs({ status: '4xx', limit: 200 })
    const codes = new Set(logs.logs.map((log) => log.errorCode))
    expect(codes.has('key_disabled')).toBe(true)
    expect(codes.has('quota_exceeded')).toBe(true)
  })
})

describe('mock 网关空数据', () => {
  it('空密钥/空日志/空用量都可以返回空结构', async () => {
    useMock({
      gatewayKeys: [],
      gatewayLogs: [] as RequestLogEntry[],
      gatewayUsage: [],
    })

    expect((await api.listKeys()).keys).toEqual([])
    expect((await api.listLogs()).logs).toEqual([])
    expect((await api.statsDaily(7)).days).toEqual([])
    expect((await api.statsModels()).models).toEqual([])
    expect((await api.statsKeys()).keys).toEqual([])
  })
})
