import { describe, expect, it } from 'vitest'
import { ApiError, api } from './api'
import { resetMock } from './mock'

function useMock(options: Parameters<typeof resetMock>[0] = {}) {
  resetMock({ enabled: true, latencyMs: 0, ...options })
}

async function waitJob(jobId: string, attempts = 10) {
  let job = await api.getJob(jobId)
  let guard = 0
  while (job.status !== 'done' && job.status !== 'error' && guard < attempts) {
    job = await api.getJob(jobId)
    guard += 1
  }
  return job
}

describe('mock token 统计', () => {
  it('status/overview/daily/sessions/projects 形状齐备', async () => {
    useMock()

    const status = await api.tokenStatsStatus()
    expect(status.ready).toBe(true)
    expect(status.sources.length).toBeGreaterThan(0)
    expect(status.cache.exists).toBe(true)
    expect(status.lastScan?.files).toBeGreaterThan(0)

    const overview = await api.tokenStatsOverview(30)
    expect(overview.totals.total).toBeGreaterThan(0)
    expect(overview.totals.cacheHitRate).not.toBeNull()
    expect(overview.models.length).toBeGreaterThan(0)
    expect(overview.projects.length).toBeGreaterThan(0)

    const daily = await api.tokenStatsDaily(7)
    expect(daily.days).toHaveLength(7)
    expect(daily.days[0]).toHaveProperty('bySource')
    expect(daily.days[0]).toHaveProperty('byModel')

    const sessions = await api.tokenStatsSessions(50)
    expect(sessions.sessions.length).toBeGreaterThan(0)
    expect(sessions.sessions[0].total).toBeGreaterThanOrEqual(sessions.sessions[1]?.total ?? 0)

    const projects = await api.tokenStatsProjects(20)
    expect(projects.projects[0]).toHaveProperty('sessions')
  })

  it('refresh 走 202 + job，完成后扫描态结束、数据时间刷新', async () => {
    useMock()
    const before = await api.tokenStatsStatus()

    const accepted = await api.tokenStatsRefresh()
    expect(accepted.jobId).toBeTruthy()
    const job = await waitJob(accepted.jobId)
    expect(job.status).toBe('done')
    expect(job.type).toBe('tokenstats.scan')

    const after = await api.tokenStatsStatus()
    expect(after.scanning).toBe(false)
    expect(after.generatedAt).not.toBe(before.generatedAt)
    expect(after.lastScan).not.toBeNull()
  })

  it('扫描中再触发返回 409 scan_in_progress', async () => {
    useMock({ tokenStats: { scanning: true } })

    const error = await api.tokenStatsRefresh().catch((reason) => reason)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 409, code: 'scan_in_progress' })
  })

  it('空数据：totals 全 0、无会话、ready=false', async () => {
    useMock({ tokenStats: { empty: true } })

    const status = await api.tokenStatsStatus()
    expect(status.ready).toBe(false)

    const overview = await api.tokenStatsOverview(30)
    expect(overview.totals.total).toBe(0)
    expect(overview.totals.cacheHitRate).toBeNull()

    const sessions = await api.tokenStatsSessions(50)
    expect(sessions.sessions).toEqual([])
  })
})

describe('mock 会话关联', () => {
  it('列表按 client 过滤，同步返回逐副本状态', async () => {
    useMock()

    const all = await api.listSessionLinks()
    expect(all.links).toHaveLength(2)

    const workbuddy = await api.listSessionLinks('workbuddy')
    expect(workbuddy.links).toHaveLength(1)
    expect(workbuddy.links[0].client).toBe('workbuddy')

    const link = all.links[0]
    const response = await api.syncSessionLink(link.id, { overwrite: false })
    expect(response.linkId).toBe(link.id)
    expect(response.results.length).toBe(2)
    const appended = response.results.find((item) => item.status === 'appended')
    const conflict = response.results.find((item) => item.status === 'conflict')
    expect(appended?.appended).toBeGreaterThan(0)
    expect(conflict?.conflict).toBeTruthy()
    expect(response.ok).toBe(false)
  })

  it('overwrite=true 覆盖冲突并回写新基线', async () => {
    useMock()
    const link = (await api.listSessionLinks('workbuddy')).links[0]

    const response = await api.syncSessionLink(link.id, { overwrite: true })

    expect(response.ok).toBe(true)
    expect(response.results.every((item) => item.status !== 'conflict')).toBe(true)
    const overwritten = response.results.find((item) => item.overwritten)
    expect(overwritten?.newBaselineHash).toBeTruthy()

    const refreshed = (await api.listSessionLinks('workbuddy')).links[0]
    expect(refreshed.copies.some((copy) => copy.status === 'overwritten')).toBe(true)
  })

  it('单副本同步按 targetAccountId 过滤，删除后列表减少', async () => {
    useMock()
    const link = (await api.listSessionLinks('workbuddy')).links[0]
    const target = link.copies[0].accountId

    const response = await api.syncSessionLink(link.id, {
      overwrite: false,
      targetAccountId: target,
    })
    expect(response.results).toHaveLength(1)
    expect(response.results[0].accountId).toBe(target)

    await api.deleteSessionLink(link.id)
    expect((await api.listSessionLinks()).links).toHaveLength(1)
    await expect(api.deleteSessionLink('link_missing')).rejects.toMatchObject({
      status: 404,
      code: 'link_not_found',
    })
  })

  it('sidecar 未运行时返回 503', async () => {
    useMock({ sidecarDown: true })

    await expect(api.listSessionLinks()).rejects.toMatchObject({
      status: 503,
      code: 'sidecar_unavailable',
    })
  })
})

describe('mock 自动轮换', () => {
  it('设置保存后状态跟随，run-now 走 job 并记录结果', async () => {
    useMock()

    const before = await api.rotateStatus()
    expect(before.enabled).toBe(false)
    expect(before.nextRunAt).toBeNull()

    await api.updateSettings({
      autoRotate: { enabled: true, strategy: 'richest', intervalMinutes: 60 },
    })
    const after = await api.rotateStatus()
    expect(after.enabled).toBe(true)
    expect(after.strategy).toBe('richest')
    expect(after.nextRunAt).toBeTruthy()

    const accepted = await api.rotateRunNow()
    const dup = await api.rotateRunNow()
    expect(dup.jobId).toBe(accepted.jobId)

    const job = await waitJob(accepted.jobId)
    expect(job.status).toBe('done')
    expect(job.type).toBe('rotate.run')

    const done = await api.rotateStatus()
    expect(done.lastRunAt).toBeTruthy()
    expect(done.lastResult).toMatchObject({ ok: true })
  })

  it('autoRotate 非法值 422 且带 field', async () => {
    useMock()

    const error = await api
      .updateSettings({ autoRotate: { intervalMinutes: 1 } })
      .catch((reason) => reason)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 422, code: 'invalid_request' })
    expect((error as ApiError).details?.field).toBe('autoRotate.intervalMinutes')
  })
})
