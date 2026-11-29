import { describe, expect, it } from 'vitest'
import { api } from './api'
import { mockCheckinLogs, mockSettings, resetMock } from './mock'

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

  it('health 返回 sidecar 状态（sidecarDown 时一致为 down）', async () => {
    useMock()
    expect((await api.health()).sidecar).toBe('ready')

    resetMock({ enabled: true, latencyMs: 0, sidecarDown: true })
    expect((await api.health()).sidecar).toBe('down')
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

describe('mock 设置接口', () => {
  it('返回契约形状：scheduler + credits，times 为 HH:MM', async () => {
    useMock()

    const settings = await api.getSettings()

    expect(settings.scheduler.checkin).toEqual({ enabled: true, times: ['09:00'] })
    expect(settings.scheduler.keepalive).toEqual({ enabled: true, times: ['22:00'] })
    expect(settings.scheduler.active).toEqual({ enabled: false, times: ['10:00'] })
    expect(settings.credits).toEqual({ cacheTtlSec: 60, staleSec: 300, autoRefreshMinutes: 0 })
  })

  it('开机自启默认关闭，PUT 后 GET 回显；非 Windows 拒绝写入', async () => {
    useMock()

    expect(await api.getAutostart()).toEqual({ supported: true, enabled: false })

    await api.setAutostart({ enabled: true })
    expect((await api.getAutostart()).enabled).toBe(true)

    await api.setAutostart({ enabled: false })
    expect((await api.getAutostart()).enabled).toBe(false)

    resetMock({ enabled: true, latencyMs: 0, autostart: { supported: false } })
    await expect(api.setAutostart({ enabled: true })).rejects.toMatchObject({
      status: 422,
      code: 'autostart_unsupported',
    })
  })

  it('开机自启写入失败返回 500 autostart_failed', async () => {
    resetMock({ enabled: true, latencyMs: 0, autostartFails: true })

    await expect(api.setAutostart({ enabled: true })).rejects.toMatchObject({
      status: 500,
      code: 'autostart_failed',
    })
    expect((await api.getAutostart()).enabled).toBe(false)
  })

  it('autoRefreshMinutes 默认 0，PUT 后 GET 回显', async () => {
    useMock()

    expect((await api.getSettings()).credits.autoRefreshMinutes).toBe(0)

    await api.updateSettings({ credits: { autoRefreshMinutes: 30 } })
    expect((await api.getSettings()).credits.autoRefreshMinutes).toBe(30)
  })

  it('部分补丁只改指定字段，返回完整配置', async () => {
    useMock()

    const updated = await api.updateSettings({
      scheduler: { checkin: { enabled: false, times: ['18:00', '09:00', '09:00'] } },
    })

    // 服务端负责去重升序
    expect(updated.scheduler.checkin).toEqual({ enabled: false, times: ['09:00', '18:00'] })
    expect(updated.scheduler.keepalive).toEqual({ enabled: true, times: ['22:00'] })
    expect(updated.credits).toEqual({ cacheTtlSec: 60, staleSec: 300, autoRefreshMinutes: 0 })

    const credits = await api.updateSettings({ credits: { staleSec: 600 } })
    expect(credits.credits).toEqual({ cacheTtlSec: 60, staleSec: 600, autoRefreshMinutes: 0 })
    expect(mockSettings()).toEqual(credits)
  })

  it('非法值返回 422 且不落库', async () => {
    useMock()

    await expect(
      api.updateSettings({ scheduler: { checkin: { times: ['24:00'] } } }),
    ).rejects.toMatchObject({ status: 422, code: 'invalid_request' })

    await expect(
      api.updateSettings({
        scheduler: {
          checkin: { times: ['01:00', '02:00', '03:00', '04:00', '05:00', '06:00', '07:00'] },
        },
      }),
    ).rejects.toMatchObject({ status: 422, code: 'invalid_request' })

    await expect(
      api.updateSettings({ credits: { cacheTtlSec: 3_601 } }),
    ).rejects.toMatchObject({ status: 422, code: 'invalid_request' })

    await expect(
      api.updateSettings({ scheduler: { active: { times: [] } } }),
    ).rejects.toMatchObject({ status: 422, code: 'invalid_request' })

    expect(mockSettings().scheduler.checkin.times).toEqual(['09:00'])
  })
})

describe('mock 任务日志接口', () => {
  it('按 id 倒序返回最近 N 条，且没有分页游标', async () => {
    useMock()

    const first = await api.listCheckinLogs({ limit: 10 })
    expect(first.logs).toHaveLength(10)
    expect(first.logs[0].id).toBe(48)
    expect(first.logs[9].id).toBe(39)
    expect(first).not.toHaveProperty('nextBefore')
  })

  it('支持 accountId 筛选，limit 夹在 1..500', async () => {
    useMock()

    const byAccount = await api.listCheckinLogs({ accountId: 'acc_mock_ai_01', limit: 5 })
    expect(byAccount.logs).toHaveLength(5)
    expect(byAccount.logs.every((log) => log.accountId === 'acc_mock_ai_01')).toBe(true)

    const huge = await api.listCheckinLogs({ limit: 9999 })
    expect(huge.logs).toHaveLength(48)

    const tiny = await api.listCheckinLogs({ limit: 0 })
    expect(tiny.logs).toHaveLength(1)
  })
})

describe('mock 签到任务', () => {
  it('全部签到完成后写入日志并更新 lastCheckinAt', async () => {
    useMock()
    const before = mockCheckinLogs().length

    const { jobId } = await api.checkinAll()
    let job = await api.getJob(jobId)
    let guard = 0
    while (job.status !== 'done' && guard < 10) {
      job = await api.getJob(jobId)
      guard += 1
    }

    expect(job.status).toBe('done')
    expect(job.type).toBe('checkin.run')
    expect(job.total).toBe(3)
    expect(job.progress).toBe(3)

    const logs = mockCheckinLogs()
    expect(logs.length).toBe(before + 3)
    expect(logs.at(-1)?.kind).toBe('checkin')
    expect(logs.at(-1)?.status).toBe('ok')

    const accounts = (await api.listAccounts()).accounts
    expect(accounts.every((account) => account.lastCheckinAt !== null)).toBe(true)
  })

  it('模型限额 scannedAt 返回 ISO 字符串', async () => {
    useMock()

    const result = await api.listRateLimits()
    expect(typeof result.scannedAt).toBe('string')
    expect(Number.isNaN(Date.parse(result.scannedAt))).toBe(false)
    expect(result.source).toBe('gateway')
  })

  it('单账号签到 job.total 为 1，未知账号 404', async () => {
    useMock()

    const { jobId } = await api.checkinAccount('acc_mock_cn_01')
    const job = await api.getJob(jobId)
    expect(job.total).toBe(1)
    expect(job.type).toBe('checkin.run')

    // 重复提交返回同一个进行中的 job
    const again = await api.checkinAccount('acc_mock_cn_01')
    expect(again.jobId).toBe(jobId)

    await expect(api.checkinAccount('acc_missing')).rejects.toMatchObject({
      status: 404,
      code: 'account_not_found',
    })
  })
})
