import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api, setAdminToken } from './api'
import { setMockEnabled } from './mock'
import type { Account, Job } from './types'

const accountFixture: Account = {
  id: 'acc_01H',
  variant: 'cn',
  nickname: 'Ablaze',
  uidMasked: 'u***1234',
  status: 'active',
  tokenExpiresAt: '2026-12-01T00:00:00+08:00',
  credits: {
    remaining: 1234,
    capacity: 2000,
    soonestExpireAt: '2026-12-03T00:00:00+08:00',
    updatedAt: '2026-11-25T21:59:00+08:00',
    stale: false,
    error: null,
  },
  lastCheckinAt: '2026-11-25T09:00:00+08:00',
  createdAt: '2026-11-20T10:00:00+08:00',
  updatedAt: '2026-11-25T21:59:00+08:00',
}

const jobFixture: Job = {
  id: 'job_01H',
  type: 'credits.refresh',
  status: 'running',
  progress: 1,
  total: 3,
  message: '正在刷新 1/3',
  result: {},
  error: null,
  createdAt: '2026-11-25T22:00:00+08:00',
  updatedAt: '2026-11-25T22:00:01+08:00',
}

interface Stub {
  fetchMock: ReturnType<typeof vi.fn>
  calls: Array<[string, RequestInit | undefined]>
}

/** 最小 Response 桩：客户端只读 status 与 text()。 */
function stubResponse(status: number, body: unknown): Stub {
  const calls: Array<[string, RequestInit | undefined]> = []
  const fetchMock = vi.fn(async (input: unknown, init?: RequestInit) => {
    calls.push([String(input), init])
    const text = body === undefined ? '' : JSON.stringify(body)
    return { status, text: async () => text } as unknown as Response
  })
  vi.stubGlobal('fetch', fetchMock)
  return { fetchMock, calls }
}

beforeEach(() => {
  setMockEnabled(false)
  localStorage.clear()
})

afterEach(() => {
  setMockEnabled(null)
})

describe('api.listAccounts', () => {
  it('解析账号快照并保留契约字段', async () => {
    const { fetchMock, calls } = stubResponse(200, {
      accounts: [accountFixture],
      snapshotAt: '2026-11-25T22:00:00+08:00',
    })

    const snapshot = await api.listAccounts()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(calls[0][0]).toBe('/api/accounts')
    expect(calls[0][1]?.method).toBe('GET')
    expect(snapshot.snapshotAt).toBe('2026-11-25T22:00:00+08:00')
    expect(snapshot.accounts).toHaveLength(1)
    expect(snapshot.accounts[0]).toMatchObject({
      id: 'acc_01H',
      variant: 'cn',
      nickname: 'Ablaze',
      uidMasked: 'u***1234',
      status: 'active',
    })
    expect(snapshot.accounts[0].credits?.remaining).toBe(1234)
  })

  it('credits 为 null 时保持 null（契约允许从未查询）', async () => {
    stubResponse(200, {
      accounts: [{ ...accountFixture, credits: null, lastCheckinAt: null }],
      snapshotAt: '2026-11-25T22:00:00+08:00',
    })

    const snapshot = await api.listAccounts()

    expect(snapshot.accounts[0].credits).toBeNull()
    expect(snapshot.accounts[0].lastCheckinAt).toBeNull()
  })
})

describe('错误处理', () => {
  it('契约错误体转成 ApiError（status + code + message）', async () => {
    stubResponse(404, { error: { code: 'account_not_found', message: '账号不存在' } })

    const error = await api.getAccount('acc_missing').catch((reason: unknown) => reason)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 404,
      code: 'account_not_found',
      message: '账号不存在',
    })
  })

  it('非 JSON 错误体退化成 http_error', async () => {
    const fetchMock = vi.fn(async () => ({ status: 502, text: async () => '<html>bad gateway' }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(api.health()).rejects.toMatchObject({ status: 502, code: 'http_error' })
  })

  it('网络不可达时报 network_error 而不是抛原始 TypeError', async () => {
    const fetchMock = vi.fn(async () => {
      throw new TypeError('Failed to fetch')
    })
    vi.stubGlobal('fetch', fetchMock)

    const error = await api.health().catch((reason: unknown) => reason)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 0, code: 'network_error' })
  })

  it('204 空响应解析为 undefined', async () => {
    const fetchMock = vi.fn(async () => ({ status: 204, text: async () => '' }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(api.deleteAccount('acc_01H')).resolves.toBeUndefined()
    expect(fetchMock).toHaveBeenCalledWith('/api/accounts/acc_01H', expect.objectContaining({ method: 'DELETE' }))
  })
})

describe('登录接口', () => {
  it('startLogin 发送 variant 并解析二维码与轮询间隔', async () => {
    const { calls } = stubResponse(200, {
      flowId: 'flow_01H',
      variant: 'ai',
      qrImageDataUrl: 'data:image/png;base64,AAAA',
      expiresAt: '2026-11-25T22:05:00+08:00',
      pollIntervalMs: 1500,
    })

    const start = await api.startLogin('ai')

    expect(calls[0][0]).toBe('/api/auth/login/start')
    expect(calls[0][1]?.method).toBe('POST')
    expect(JSON.parse(String(calls[0][1]?.body))).toEqual({ variant: 'ai' })
    expect(start.qrImageDataUrl).toBe('data:image/png;base64,AAAA')
    expect(start.pollIntervalMs).toBe(1500)
  })

  it('getLoginFlow 解析状态与 account', async () => {
    stubResponse(200, { flowId: 'flow_01H', status: 'confirmed', account: accountFixture, error: null })

    const flow = await api.getLoginFlow('flow_01H')

    expect(flow.status).toBe('confirmed')
    expect(flow.account?.id).toBe('acc_01H')
  })
})

describe('任务接口', () => {
  it('refreshAllCredits 解析 202 的 jobId', async () => {
    stubResponse(202, { jobId: 'job_01H' })
    await expect(api.refreshAllCredits()).resolves.toEqual({ jobId: 'job_01H' })
  })

  it('refreshAccountCredits 命中单账号路径', async () => {
    const { calls } = stubResponse(202, { jobId: 'job_02H' })

    await api.refreshAccountCredits('acc_01H')

    expect(calls[0][0]).toBe('/api/accounts/acc_01H/credits/refresh')
    expect(calls[0][1]?.method).toBe('POST')
  })

  it('getJob 解析进度与结构化错误', async () => {
    stubResponse(200, { ...jobFixture, error: { code: 'upstream_timeout', message: '上游超时' } })

    const job = await api.getJob('job_01H')

    expect(job.progress).toBe(1)
    expect(job.total).toBe(3)
    expect(job.error).toMatchObject({ code: 'upstream_timeout' })
  })

  it('listJobs 拼接查询参数', async () => {
    const { calls } = stubResponse(200, { jobs: [] })

    await api.listJobs({ status: 'running', limit: 5 })

    expect(calls[0][0]).toBe('/api/jobs?status=running&limit=5')
  })
})

describe('鉴权头', () => {
  it('未设置 token 时不带 Authorization', async () => {
    const { calls } = stubResponse(200, { ok: true, version: '0.1.0', uptimeSec: 1, sidecar: 'down' })

    await api.health()

    const headers = (calls[0][1]?.headers ?? {}) as Record<string, string>
    expect(headers.Authorization).toBeUndefined()
  })

  it('设置 token 后附加 Bearer 头（token 只进请求头，不参与渲染）', async () => {
    setAdminToken('dummy-admin-token')
    const { calls } = stubResponse(200, { ok: true, version: '0.1.0', uptimeSec: 1, sidecar: 'down' })

    await api.health()

    const headers = (calls[0][1]?.headers ?? {}) as Record<string, string>
    expect(headers.Authorization).toBe('Bearer dummy-admin-token')
  })
})

describe('设置与签到接口', () => {
  const settingsFixture = {
    scheduler: {
      checkin: { enabled: true, times: ['09:00'] },
      keepalive: { enabled: true, times: ['22:00'] },
      active: { enabled: false, times: ['10:00'] },
    },
    credits: { cacheTtlSec: 60, staleSec: 300, autoRefreshMinutes: 0 },
  }

  it('getSettings 解析顶层 scheduler / credits', async () => {
    stubResponse(200, settingsFixture)

    const settings = await api.getSettings()

    expect(settings.scheduler.checkin.times).toEqual(['09:00'])
    expect(settings.credits).toEqual({ cacheTtlSec: 60, staleSec: 300, autoRefreshMinutes: 0 })
  })

  it('updateSettings 只发送传入的嵌套字段', async () => {
    const { calls } = stubResponse(200, {
      ...settingsFixture,
      credits: { cacheTtlSec: 120, staleSec: 300, autoRefreshMinutes: 0 },
    })

    const result = await api.updateSettings({ credits: { cacheTtlSec: 120 } })

    expect(calls[0][0]).toBe('/api/settings')
    expect(calls[0][1]?.method).toBe('PUT')
    expect(JSON.parse(String(calls[0][1]?.body))).toEqual({ credits: { cacheTtlSec: 120 } })
    expect(result.credits.cacheTtlSec).toBe(120)
  })

  it('签到接口命中单账号与全部路径，且不带请求体', async () => {
    const { calls } = stubResponse(202, { jobId: 'job_9' })

    await api.checkinAccount('acc_1')
    expect(calls[0][0]).toBe('/api/accounts/acc_1/checkin')
    expect(calls[0][1]?.method).toBe('POST')
    expect(calls[0][1]?.body).toBeUndefined()

    await api.checkinAll()
    expect(calls[1][0]).toBe('/api/accounts/checkin')
    expect(calls[1][1]?.method).toBe('POST')
  })

  it('listCheckinLogs 只拼接 accountId 与 limit', async () => {
    const { calls } = stubResponse(200, { logs: [] })

    await api.listCheckinLogs({ accountId: 'acc_1', limit: 20 })

    expect(calls[0][0]).toBe('/api/checkin/logs?accountId=acc_1&limit=20')
  })
})
