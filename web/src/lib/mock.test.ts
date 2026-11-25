import { describe, expect, it } from 'vitest'
import { api } from './api'
import { resetMock } from './mock'

/** 全部走 mock 通道：验证 VITE_MOCK=1 时前端可独立跑通契约流程。 */
function useMock(overrides: Parameters<typeof resetMock>[0] = {}): void {
  resetMock({ enabled: true, latencyMs: 0, pollIntervalMs: 30, ...overrides })
}

describe('mock 账号数据', () => {
  it('返回 3 个契约样例账号，且不含任何凭据字段', async () => {
    useMock()

    const snapshot = await api.listAccounts()

    expect(snapshot.accounts).toHaveLength(3)
    expect(snapshot.snapshotAt).toBeTruthy()
    const keys = Object.keys(snapshot.accounts[0])
    expect(keys).toEqual(
      expect.arrayContaining([
        'id',
        'variant',
        'nickname',
        'uidMasked',
        'status',
        'tokenExpiresAt',
        'credits',
        'lastCheckinAt',
        'createdAt',
        'updatedAt',
      ]),
    )
    expect(keys).not.toContain('accessToken')
    expect(keys).not.toContain('refreshToken')
    expect(keys).not.toContain('cookie')
    expect(keys).not.toContain('raw')
  })

  it('覆盖 active / need_relogin 与 stale 积分、未查询积分', async () => {
    useMock()

    const { accounts } = await api.listAccounts()
    const byId = new Map(accounts.map((account) => [account.id, account]))

    expect(byId.get('acc_mock_cn_01')?.status).toBe('active')
    expect(byId.get('acc_mock_cn_01')?.credits?.stale).toBe(false)
    expect(byId.get('acc_mock_ai_01')?.credits?.stale).toBe(true)
    expect(byId.get('acc_mock_cn_02')?.status).toBe('need_relogin')
    expect(byId.get('acc_mock_cn_02')?.credits).toBeNull()
  })

  it('health 返回 sidecar 状态', async () => {
    useMock()
    const health = await api.health()
    expect(health.ok).toBe(true)
    expect(health.sidecar).toBe('down')
  })
})

describe('mock 登录流程', () => {
  it('pending → scanned → confirmed，并在确认后新增账号', async () => {
    useMock()

    const start = await api.startLogin('cn')
    expect(start.qrImageDataUrl.startsWith('data:image/png;base64,')).toBe(true)
    expect(start.pollIntervalMs).toBe(30)

    const first = await api.getLoginFlow(start.flowId)
    expect(first.status).toBe('pending')
    expect(first.account ?? null).toBeNull()

    const second = await api.getLoginFlow(start.flowId)
    expect(second.status).toBe('scanned')

    const third = await api.getLoginFlow(start.flowId)
    expect(third.status).toBe('confirmed')
    expect(third.account?.variant).toBe('cn')
    expect(third.account?.credits).toBeNull()

    const after = await api.listAccounts()
    expect(after.accounts).toHaveLength(4)
  })

  it('同一 variant 重复 start 复用活跃 flow', async () => {
    useMock()

    const first = await api.startLogin('ai')
    const second = await api.startLogin('ai')

    expect(second.flowId).toBe(first.flowId)
  })

  it('flow 进入 expired 后可重新获取二维码', async () => {
    useMock({ loginSequence: ['pending', 'expired'] })

    const start = await api.startLogin('cn')
    await api.getLoginFlow(start.flowId)
    const expired = await api.getLoginFlow(start.flowId)
    expect(expired.status).toBe('expired')

    const restarted = await api.startLogin('cn')
    expect(restarted.flowId).not.toBe(start.flowId)
    expect((await api.getLoginFlow(restarted.flowId)).status).toBe('pending')
  })

  it('cancel 之后状态为 cancelled', async () => {
    useMock()

    const start = await api.startLogin('ai')
    await api.cancelLogin(start.flowId)

    const flow = await api.getLoginFlow(start.flowId)
    expect(flow.status).toBe('cancelled')
  })
})

describe('mock 积分刷新任务', () => {
  it('刷新全部：进度推进到 done 并更新积分数据时间', async () => {
    useMock()

    const before = await api.listAccounts()
    expect(before.accounts.find((account) => account.id === 'acc_mock_ai_01')?.credits?.stale).toBe(
      true,
    )

    const { jobId } = await api.refreshAllCredits()
    let job = await api.getJob(jobId)
    const statuses = [job.status]
    while (job.status !== 'done' && statuses.length < 10) {
      job = await api.getJob(jobId)
      statuses.push(job.status)
    }

    expect(job.status).toBe('done')
    expect(job.total).toBe(3)
    expect(job.progress).toBe(3)
    expect(statuses).toContain('running')

    const after = await api.listAccounts()
    const refreshed = after.accounts.find((account) => account.id === 'acc_mock_ai_01')
    expect(refreshed?.credits?.stale).toBe(false)
    expect(refreshed?.credits?.updatedAt).not.toBe(
      before.accounts.find((account) => account.id === 'acc_mock_ai_01')?.credits?.updatedAt,
    )
  })

  it('单账号刷新 job.total 为 1', async () => {
    useMock()

    const { jobId } = await api.refreshAccountCredits('acc_mock_cn_01')
    const job = await api.getJob(jobId)

    expect(job.total).toBe(1)
    expect(job.type).toBe('credits.refresh')
  })

  it('并行刷新同一账号复用同一 jobId', async () => {
    useMock()

    const first = await api.refreshAccountCredits('acc_mock_cn_01')
    const second = await api.refreshAccountCredits('acc_mock_cn_01')

    expect(second.jobId).toBe(first.jobId)
  })
})

describe('mock 删除账号', () => {
  it('删除后列表减少', async () => {
    useMock()

    await api.deleteAccount('acc_mock_cn_02')

    const snapshot = await api.listAccounts()
    expect(snapshot.accounts).toHaveLength(2)
    expect(snapshot.accounts.some((account) => account.id === 'acc_mock_cn_02')).toBe(false)
  })

  it('删除不存在的账号返回 account_not_found', async () => {
    useMock()

    await expect(api.deleteAccount('acc_missing')).rejects.toMatchObject({
      status: 404,
      code: 'account_not_found',
    })
  })
})
