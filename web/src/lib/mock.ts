import { isTerminalFlowStatus, isTerminalJobStatus } from './format'
import { MOCK_QR_PNG_DATA_URL } from './mock-qr'
import { createGatewayMockState, handleGatewayMock, type GatewayMockState } from './mock-gateway'
import { handlePlaygroundMock, type PlaygroundMockOptions } from './mock-playground'
import { createLinksMockState, handleLinksMock, type LinksMockOptions, type LinksMockState } from './mock-links'
import { createRotateMockState, markRotateDone, rotateStatusPayload, type RotateMockState } from './mock-rotate'
import {
  createTokenStatsMockState,
  markTokenStatsScanDone,
  tokenStatsDailyPayload,
  tokenStatsOverviewPayload,
  tokenStatsProjectsPayload,
  tokenStatsSessionsPayload,
  tokenStatsStatusPayload,
  type TokenStatsMockOptions,
  type TokenStatsMockState,
} from './mock-tokenstats'
import type {
  Account,
  AccountsSnapshot,
  AutostartStatus,
  ApiErrorBody,
  CheckinKind,
  CheckinLog,
  CheckinLogStatus,
  CheckinLogsResponse,
  ClientProbe,
  ClientsResponse,
  Health,
  Job,
  JobAccepted,
  JobsResponse,
  LoginFlow,
  LoginFlowStatus,
  LoginStartResponse,
  ScheduleKind,
  SessionCopyStatus,
  SessionDetail,
  SessionSummary,
  SessionsClient,
  SessionsResponse,
  GatewaySettings,
  KeyView,
  ModelItem,
  RateLimitAccount,
  PlaygroundChatRequest,
  RequestLogEntry,
  StatsDailyPoint,
  ScheduleTimes,
  Settings,
  SwitchRequest,
  Variant,
} from './types'

/**
 * 前端契约 mock。
 *
 * - `VITE_MOCK=1 pnpm dev` 时接管 api.ts 的全部请求，无需后端即可走通账号页与登录流程。
 * - 时间推进全部由“轮询次数”驱动而不是真实定时器，测试可以确定性地走到终态。
 * - 只用于开发/测试，不进入任何真实数据路径；不含 token 字段（契约本身也没有）。
 */

export interface MockRequest {
  method: string
  path: string
  body?: unknown
}

export interface MockResult {
  status: number
  body: unknown
}

export interface MockOptions {
  /** 覆盖 VITE_MOCK 判断，测试用。 */
  enabled?: boolean
  latencyMs?: number
  pollIntervalMs?: number
  accounts?: Account[]
  /** 登录流程每次轮询推进到的状态序列，最后一个会一直保持。 */
  loginSequence?: LoginFlowStatus[]
  /** 覆盖调度/积分缓存配置。 */
  settings?: Settings
  /** 覆盖任务日志；不传则按样例账号生成。 */
  checkinLogs?: CheckinLog[]
  /** 覆盖五端探测结果。 */
  clients?: ClientProbe[]
  /** 按 target 追加探测延迟（毫秒），用于验证首屏逐端亮起。 */
  clientLatencies?: Record<string, number>
  /** 模拟 sidecar 未启动：clients/switch/sessions 全部 503 sidecar_unavailable。 */
  sidecarDown?: boolean
  /** 覆盖模型限额台账；不传则生成 Ablaze/Nova 两组样例。 */
  rateLimits?: RateLimitAccount[]
  /** 强制切号任务返回 restartRequired（验证 CLI 重启提示）。 */
  switchRestartRequired?: boolean
  /** 生成多少条会话（按 client）。 */
  sessionCounts?: Partial<Record<SessionsClient, number>>
  /** 覆盖会话 id（用于复制结果 copied/already/error 的确定性断言）。 */
  sessionIds?: Partial<Record<SessionsClient, string[]>>
  /** 网关管理面：密钥 / 日志 / 用量 / 设置。 */
  gatewayKeys?: KeyView[]
  gatewayLogs?: RequestLogEntry[]
  gatewayUsage?: StatsDailyPoint[]
  gatewaySettings?: GatewaySettings
  /** 模拟上游目录探测失败：refresh=true 回退静态清单。 */
  gatewayModelsProbeFails?: boolean
  /** 模型目录覆盖。 */
  gatewayModels?: ModelItem[]
  /** 测试台的流式行为（分片数、usage/credit 缺失、错误帧）。 */
  playground?: PlaygroundMockOptions
  /** 本机 token 统计（空数据/扫描中）。 */
  tokenStats?: TokenStatsMockOptions
  /** 会话关联数据；forceConflict 强制每个副本都冲突。 */
  sessionLinks?: LinksMockOptions
  /** 开机自启状态覆盖（默认 Windows + 关闭）。 */
  autostart?: Partial<AutostartStatus>
  /** 模拟注册表写入失败：PUT 返回 500 autostart_failed。 */
  autostartFails?: boolean
}

interface MockJobState {
  job: Job
  accountIds: string[]
  /** 首次轮询只回 running，让 UI 有机会显示进度。 */
  warmupTicks: number
  /** 切号/复制任务完成时用来拼 result 的原始请求。 */
  meta?: Record<string, unknown>
}

interface MockFlowState {
  flowId: string
  variant: Variant
  polls: number
  createdAt: number
  expiresAt: number
  status: LoginFlowStatus
  accountId: string | null
  error: string | null
}

interface MockState {
  accounts: Account[]
  jobs: Map<string, MockJobState>
  flows: Map<string, MockFlowState>
  latencyMs: number
  pollIntervalMs: number
  loginSequence: LoginFlowStatus[]
  settings: Settings
  clients: ClientProbe[]
  clientLatencies: Record<string, number>
  sidecarDown: boolean
  rateLimits: RateLimitAccount[]
  rateLimitScannedAt: string
  autostart: AutostartStatus
  autostartFails: boolean
  switchRestartRequired: boolean
  sessions: Map<string, SessionSummary[]>
  sessionCounts: { workbuddy: number; ide: number; vscode: number }
  sessionIds: Partial<Record<SessionsClient, string[]>>
  gateway: GatewayMockState
  playground: PlaygroundMockOptions
  tokenStats: TokenStatsMockState
  links: LinksMockState
  rotate: RotateMockState
  checkinLogs: CheckinLog[]
  nextLogId: number
  /** 最近的请求，供测试断言“只提交改动项”之类的行为。 */
  requests: MockRequest[]
  seq: number
  startedAt: number
}

const DEFAULT_POLL_INTERVAL_MS = 700
const DEFAULT_LOGIN_SEQUENCE: LoginFlowStatus[] = ['pending', 'scanned', 'confirmed']
const ACTIVE_FLOW_STATUSES: LoginFlowStatus[] = ['pending', 'scanned']

/** 默认配置与契约示例一致：times 为 "HH:MM"，签到/保活开启，活跃默认关闭。 */
export const DEFAULT_SETTINGS: Settings = {
  scheduler: {
    checkin: { enabled: true, times: ['09:00'] },
    keepalive: { enabled: true, times: ['22:00'] },
    active: { enabled: false, times: ['10:00'] },
  },
  credits: { cacheTtlSec: 60, staleSec: 300, autoRefreshMinutes: 0 },
  autoRotate: { enabled: false, strategy: 'soonest', intervalMinutes: 30, target: 'cli', switchWhenRunning: false },
}

/** 五端默认探测结果：CLI 仅国内版可用，jetbrains/vscode 标记为支持但未安装。 */
function defaultClients(): ClientProbe[] {
  return [
    { target: 'workbuddy', installed: true, running: true, runningKnown: true, accountId: null, accountIds: [], version: '5.5.3', supported: true },
    { target: 'ide', installed: true, running: false, runningKnown: true, accountId: null, accountIds: ['acc_mock_cn_01', 'acc_mock_ai_01'], version: '1.2.0', supported: true },
    { target: 'cli', installed: true, running: false, runningKnown: true, accountId: 'acc_mock_ai_01', accountIds: ['acc_mock_ai_01'], version: '0.9.4', supported: true },
    { target: 'vscode', installed: false, running: false, runningKnown: true, accountId: null, accountIds: [], version: null, supported: true },
    {
      target: 'jetbrains',
      installed: false,
      running: false,
      runningKnown: false,
      accountId: null,
      accountIds: [],
      version: null,
      supported: false,
      detail: { reason: '当前平台未实现' },
    },
  ]
}

const MAX_TIMES_PER_SCHEDULE = 6
const TIME_PATTERN = /^([01]\d|2[0-3]):[0-5]\d$/

interface LogSeed {
  kind: CheckinKind
  status: CheckinLogStatus
  message: string
}

const LOG_SEEDS: LogSeed[] = [
  { kind: 'checkin', status: 'ok', message: '签到成功 +5 积分' },
  { kind: 'active', status: 'ok', message: '活跃任务完成' },
  { kind: 'keepalive', status: 'ok', message: '保活检查通过' },
  { kind: 'checkin', status: 'already', message: '今日已签到' },
  { kind: 'keepalive', status: 'skipped', message: '未到调度时间' },
  { kind: 'active', status: 'failed', message: '上游超时，稍后重试' },
  { kind: 'checkin', status: 'ok', message: '签到成功 +5 积分' },
]

/** 生成跨账号、跨类型的样例日志；id 越大越新，默认 48 条。 */
function defaultCheckinLogs(accounts: Account[], count = 48): CheckinLog[] {
  if (accounts.length === 0) return []
  const base = nowMs()
  return Array.from({ length: count }, (_, index) => {
    const seed = LOG_SEEDS[index % LOG_SEEDS.length]
    return {
      id: index + 1,
      accountId: accounts[index % accounts.length].id,
      kind: seed.kind,
      status: seed.status,
      message: seed.message,
      // id 越大越新：index 0 是最早的一条，与真实后端 id 自增语义一致
      createdAt: new Date(base - (count - index) * minutes(47)).toISOString(),
    }
  })
}

let enabledOverride: boolean | null = null
let state = createState()

function nowMs(): number {
  return Date.now()
}

function nowIso(offsetMs = 0): string {
  return new Date(nowMs() + offsetMs).toISOString()
}

function minutes(value: number): number {
  return value * 60_000
}

function hours(value: number): number {
  return value * 3_600_000
}

function days(value: number): number {
  return value * 86_400_000
}

function errorBody(code: string, message: string, details?: Record<string, unknown>): ApiErrorBody {
  return { error: { code, message, ...(details ? { details } : {}) } }
}

function defaultRateLimits(): RateLimitAccount[] {
  const now = nowMs()
  return [
    {
      accountId: 'acc_mock_cn_01',
      limited: [
        { model: 'hunyuan-large', resetAt: now + minutes(45), firstSeenAt: now - hours(1), hitCount: 3 },
        { model: 'hunyuan-turbo', resetAt: now + minutes(134), firstSeenAt: now - hours(2), hitCount: 1 },
        // 已恢复：卡片应自动过滤，用于验证“过期自动消失”
        { model: 'gpt-4o', resetAt: now - minutes(5), firstSeenAt: now - hours(3), hitCount: 2 },
      ],
    },
    {
      accountId: 'acc_mock_ai_01',
      limited: [
        { model: 'claude-sonnet-4', resetAt: now + minutes(8), firstSeenAt: now - minutes(40), hitCount: 1 },
      ],
    },
  ]
}

function defaultAccounts(): Account[] {
  const now = nowMs()
  return [
    {
      id: 'acc_mock_cn_01',
      variant: 'cn',
      nickname: 'Ablaze',
      uidMasked: 'u***1234',
      status: 'active',
      tokenExpiresAt: new Date(now + days(6)).toISOString(),
      credits: {
        remaining: 1234,
        capacity: 2000,
        soonestExpireAt: new Date(now + days(2)).toISOString(),
        updatedAt: new Date(now - 12_000).toISOString(),
        stale: false,
        error: null,
        packages: [
          {
            remaining: 661.61,
            capacity: 661.61,
            expireAt: new Date(now + days(2)).toISOString(),
            label: '版本基础用量',
            status: 'expiring',
          },
          {
            remaining: 300,
            capacity: 838.39,
            expireAt: new Date(now + days(5)).toISOString(),
            label: '版本赠送用量',
            status: 'expiring',
          },
          {
            remaining: 200,
            capacity: 300,
            expireAt: new Date(now + days(12)).toISOString(),
            label: '平台奖励积分',
            status: 'active',
          },
          {
            remaining: 72.39,
            capacity: 200,
            expireAt: new Date(now + days(20)).toISOString(),
            label: '活动奖励积分',
            status: 'active',
          },
        ],
      },
      lastCheckinAt: new Date(now - hours(6)).toISOString(),
      checkedInToday: true,
      createdAt: new Date(now - days(5)).toISOString(),
      updatedAt: new Date(now - 12_000).toISOString(),
    },
    {
      id: 'acc_mock_ai_01',
      variant: 'ai',
      nickname: 'Nova',
      uidMasked: 'u***5678',
      status: 'active',
      tokenExpiresAt: new Date(now + days(2)).toISOString(),
      credits: {
        remaining: 480,
        capacity: 500,
        soonestExpireAt: new Date(now + days(1)).toISOString(),
        updatedAt: new Date(now - minutes(26)).toISOString(),
        stale: true,
        error: null,
        packages: [
          {
            remaining: 60.94,
            capacity: 60.94,
            expireAt: new Date(now + days(1)).toISOString(),
            label: '平台奖励积分',
            status: 'expiring',
          },
          {
            remaining: 100,
            capacity: 100,
            expireAt: new Date(now + days(2)).toISOString(),
            label: '平台奖励积分',
            status: 'expiring',
          },
          {
            remaining: 319.06,
            capacity: 339.06,
            expireAt: new Date(now + days(8)).toISOString(),
            label: '版本赠送用量',
            status: 'active',
          },
          {
            remaining: 0,
            capacity: 100,
            expireAt: new Date(now - days(1)).toISOString(),
            label: '过期限时包',
            status: 'expired',
          },
        ],
      },
      lastCheckinAt: new Date(now - days(1) - hours(2)).toISOString(),
      checkedInToday: false,
      createdAt: new Date(now - days(11)).toISOString(),
      updatedAt: new Date(now - minutes(26)).toISOString(),
    },
    {
      id: 'acc_mock_cn_02',
      variant: 'cn',
      nickname: '青柚',
      uidMasked: 'u***9012',
      status: 'need_relogin',
      tokenExpiresAt: new Date(now - hours(3)).toISOString(),
      credits: null,
      lastCheckinAt: null,
      checkedInToday: false,
      createdAt: new Date(now - days(20)).toISOString(),
      updatedAt: new Date(now - hours(3)).toISOString(),
    },
  ]
}

function createState(options: MockOptions = {}): MockState {  const accounts = (options.accounts ?? defaultAccounts()).map((account) =>
    structuredClone(account),
  )
  const logs = (options.checkinLogs ?? defaultCheckinLogs(accounts)).map((log) =>
    structuredClone(log),
  )
  return {
    accounts,
    jobs: new Map(),
    flows: new Map(),
    latencyMs: options.latencyMs ?? 120,
    pollIntervalMs: options.pollIntervalMs ?? DEFAULT_POLL_INTERVAL_MS,
    loginSequence: options.loginSequence ?? [...DEFAULT_LOGIN_SEQUENCE],
    settings: structuredClone(options.settings ?? DEFAULT_SETTINGS),
    clients: structuredClone(options.clients ?? defaultClients()),
    clientLatencies: { ...(options.clientLatencies ?? {}) },
    sidecarDown: options.sidecarDown ?? false,
    rateLimits: structuredClone(options.rateLimits ?? defaultRateLimits()),
    rateLimitScannedAt: nowIso(),
    autostart: { supported: true, enabled: false, ...(options.autostart ?? {}) },
    autostartFails: options.autostartFails ?? false,
    switchRestartRequired: options.switchRestartRequired ?? false,
    sessions: new Map(),
    sessionCounts: {
      workbuddy: options.sessionCounts?.workbuddy ?? 12,
      ide: options.sessionCounts?.ide ?? 6,
      vscode: options.sessionCounts?.vscode ?? 4,
    },
    sessionIds: structuredClone(options.sessionIds ?? {}),
    gateway: createGatewayMockState({
      keys: options.gatewayKeys,
      logs: options.gatewayLogs,
      usage: options.gatewayUsage,
      settings: options.gatewaySettings,
      models: options.gatewayModels,
      modelsProbeFails: options.gatewayModelsProbeFails,
    }),
    playground: options.playground ?? {},
    tokenStats: createTokenStatsMockState(options.tokenStats),
    links: createLinksMockState(options.sessionLinks),
    rotate: createRotateMockState(),
    checkinLogs: logs,
    nextLogId: logs.reduce((max, log) => Math.max(max, log.id), 0),
    requests: [],
    seq: 0,
    startedAt: nowMs(),
  }
}

/** 重建 mock 数据；测试在 beforeEach 里调用保证隔离。 */
export function resetMock(options: MockOptions = {}): void {
  state = createState(options)
  enabledOverride = options.enabled ?? enabledOverride
}

/** 显式开关 mock（测试用）；传 null 回到 VITE_MOCK 判断。 */
export function setMockEnabled(enabled: boolean | null): void {
  enabledOverride = enabled
}

export function isMockEnabled(): boolean {
  if (enabledOverride !== null) return enabledOverride
  return import.meta.env.VITE_MOCK === '1'
}

/** 当前 mock 账号，测试断言用。 */
export function mockAccounts(): Account[] {
  return state.accounts.map((account) => structuredClone(account))
}

/** 当前 mock 设置，测试断言用。 */
export function mockSettings(): Settings {
  return structuredClone(state.settings)
}

/** 当前 mock 任务日志，测试断言用。 */
export function mockCheckinLogs(): CheckinLog[] {
  return state.checkinLogs.map((log) => structuredClone(log))
}

/** 最近 50 条请求；用于断言“只提交改动项”这类请求形状。 */
export function mockRequests(): MockRequest[] {
  return state.requests.map((request) => structuredClone(request))
}

function nextId(prefix: string): string {
  state.seq += 1
  return `${prefix}_${state.seq.toString().padStart(4, '0')}`
}

function findAccount(id: string): Account | undefined {
  return state.accounts.find((account) => account.id === id)
}

type MockJobType =
  | 'credits.refresh'
  | 'checkin.run'
  | 'switch.run'
  | 'session.copy'
  | 'tokenstats.scan'
  | 'rotate.run'

function createJob(
  accountIds: string[],
  type: MockJobType = 'credits.refresh',
  meta?: Record<string, unknown>,
  message?: string,
  totalOverride?: number,
): MockJobState {
  const total = totalOverride ?? accountIds.length
  const id = nextId('job_mock')
  const emptyMessage = type === 'checkin.run' ? '没有需要签到的账号' : '没有需要刷新的账号'
  const job: Job = {
    id,
    type,
    status: total === 0 ? 'done' : 'queued',
    progress: 0,
    total,
    message: total === 0 ? emptyMessage : (message ?? `已排队 ${total} 个账号`),
    result: {},
    error: null,
    createdAt: nowIso(),
    updatedAt: nowIso(),
  }
  const jobState: MockJobState = { job, accountIds, warmupTicks: total === 0 ? 0 : 1, meta }
  state.jobs.set(id, jobState)
  return jobState
}

function appendCheckinLog(accountId: string, kind: CheckinKind, status: CheckinLogStatus, message: string): void {
  state.nextLogId += 1
  state.checkinLogs.push({
    id: state.nextLogId,
    accountId,
    kind,
    status,
    message,
    createdAt: nowIso(),
  })
}

function applyCreditRefresh(account: Account): void {
  const fetchedAt = nowIso()
  const previous = account.credits
  // 从未查询过的账号给一份初始快照，模拟上游首次返回
  const capacity = previous?.capacity ?? (previous ? null : 500)
  const remaining = previous
    ? previous.remaining === null
      ? null
      : Math.min(previous.capacity ?? previous.remaining + 12, previous.remaining + 12)
    : 300
  const soonestExpireAt =
    previous?.soonestExpireAt ?? (previous ? null : new Date(nowMs() + days(7)).toISOString())

  account.credits = {
    remaining,
    capacity,
    soonestExpireAt,
    updatedAt: fetchedAt,
    stale: false,
    error: null,
    packages:
      previous?.packages ??
      (remaining === null
        ? []
        : [
            {
              remaining,
              capacity: capacity ?? remaining,
              expireAt: soonestExpireAt,
              label: '首次查询赠送',
              status: 'active',
            },
          ]),
  }
  account.updatedAt = fetchedAt
}

function applyCheckin(account: Account): void {
  const checkedAt = nowIso()
  account.lastCheckinAt = checkedAt
  account.checkedInToday = true
  account.updatedAt = checkedAt
  appendCheckinLog(account.id, 'checkin', 'ok', '签到成功 +5 积分')
}

const JOB_LABELS: Record<MockJobType, { running: string; done: string }> = {
  'credits.refresh': { running: '刷新', done: '积分刷新完成' },
  'checkin.run': { running: '签到', done: '签到完成' },
  'switch.run': { running: '切换', done: '切号完成' },
  'session.copy': { running: '复制会话', done: '会话复制完成' },
  'tokenstats.scan': { running: '扫描', done: '扫描完成' },
  'rotate.run': { running: '轮换', done: '轮换完成' },
}

function buildCopyCopies(sessionIds: string[]): Array<Record<string, unknown>> {
  return sessionIds.map((sourceId) => {
    let status: SessionCopyStatus = 'copied'
    if (sourceId.endsWith('-err')) status = 'error'
    else if (sourceId.endsWith('-dup')) status = 'already'
    return {
      sourceId,
      newId: status === 'error' ? '' : `${sourceId}-copy-mock`,
      status,
      error: status === 'error' ? { code: 'session_corrupt', message: '会话索引损坏（mock）' } : null,
      workspace: status === 'error' ? null : 'mock-workspace',
    }
  })
}

function finishJob(jobState: MockJobState): void {
  const { job, meta } = jobState
  const labels = JOB_LABELS[job.type as MockJobType] ?? { running: '处理', done: '完成' }
  job.status = 'done'
  job.progress = job.total
  job.message = `${labels.done}`
  job.updatedAt = nowIso()

  if (job.type === 'credits.refresh' || job.type === 'checkin.run') {
    const isCheckin = job.type === 'checkin.run'
    job.result = isCheckin ? { checkedIn: job.total } : { refreshed: job.total }
    for (const accountId of jobState.accountIds) {
      const account = findAccount(accountId)
      if (!account) continue
      if (isCheckin) applyCheckin(account)
      else applyCreditRefresh(account)
    }
    return
  }

  if (job.type === 'tokenstats.scan') {
    markTokenStatsScanDone(state.tokenStats)
    job.result = { ok: true, files: Number(state.tokenStats.lastScan?.['files'] ?? 0), scanning: false }
    return
  }

  if (job.type === 'rotate.run') {
    markRotateDone(state.rotate)
    job.result = state.rotate.lastResult ?? { ok: true }
    return
  }

  if (job.type === 'switch.run') {
    const target = String(meta?.target ?? '')
    const accountId = String(meta?.accountId ?? '')
    const restartRequired =
      state.switchRestartRequired ||
      (meta?.restart === false && (target === 'cli' || target === 'ide'))
    job.result = {
      ok: true,
      target,
      accountId,
      restartRequired,
      sidecarJobId: `sjob_${job.id}`,
      sidecar: {
        status: 'done',
        result: { ok: true, target, uidMasked: 'u***mock', restartRequired },
      },
    }
    // 切号成功后，探测结果里的当前账号随之更新，clients 回源能看到变化
    for (const client of state.clients) {
      if (target === 'all' || client.target === target) {
        client.accountId = accountId
        client.accountIds = Array.from(new Set([...(client.accountIds ?? []), accountId]))
      }
    }
    return
  }

  const sessionIds = Array.isArray(meta?.sessionIds) ? (meta?.sessionIds as string[]) : []
  const client = String(meta?.client ?? 'workbuddy')
  const fromAccountId = String(meta?.fromAccountId ?? '')
  const toAccountId = String(meta?.toAccountId ?? '')
  const copies = buildCopyCopies(sessionIds)
  const linkSuggestion = {
    client,
    sourceAccountId: fromAccountId,
    copies: copies
      .filter((item) => item.status !== 'error')
      .map((item) => ({ accountId: toAccountId, sessionId: item.newId, updatedAt: nowIso() })),
  }
  job.result = {
    client,
    fromAccountId,
    toAccountId,
    sessionIds,
    sidecarJobId: `sjob_${job.id}`,
    linkSuggestion,
    sidecar: {
      status: 'done',
      result: {
        ok: copies.every((item) => item.status !== 'error'),
        copies,
        copiedCount: copies.filter((item) => item.status !== 'error').length,
        errorCount: copies.filter((item) => item.status === 'error').length,
        linkSuggestion,
      },
    },
  }
}

function advanceJob(jobState: MockJobState): void {
  const { job } = jobState
  if (isTerminalJobStatus(job.status)) return
  const labels = JOB_LABELS[job.type as MockJobType] ?? { running: '处理', done: '完成' }
  // 积分/签到按账号计数；切号与会话复制是百分比任务，每轮推进 34%
  const percentTask =
    job.type === 'switch.run' ||
    job.type === 'session.copy' ||
    job.type === 'rotate.run' ||
    job.type === 'tokenstats.scan'
  const step = percentTask ? 34 : 1

  if (jobState.warmupTicks > 0) {
    jobState.warmupTicks -= 1
    job.status = 'running'
    job.message = `正在${labels.running} 0/${job.total}`
    job.updatedAt = nowIso()
    return
  }

  const progress = Math.min(job.progress + step, job.total)
  job.progress = progress
  job.updatedAt = nowIso()

  if (progress >= job.total) {
    finishJob(jobState)
    return
  }

  job.status = 'running'
  job.message = `正在${labels.running} ${progress}/${job.total}`
}

function activeFlowForVariant(variant: Variant): MockFlowState | undefined {
  for (const flow of state.flows.values()) {
    if (flow.variant === variant && ACTIVE_FLOW_STATUSES.includes(flow.status)) return flow
  }
  return undefined
}

function startFlow(variant: Variant): MockFlowState {
  const existing = activeFlowForVariant(variant)
  if (existing) return existing

  const createdAt = nowMs()
  const flow: MockFlowState = {
    flowId: nextId('flow_mock'),
    variant,
    polls: 0,
    createdAt,
    expiresAt: createdAt + state.pollIntervalMs * (state.loginSequence.length + 4),
    status: 'pending',
    accountId: null,
    error: null,
  }
  state.flows.set(flow.flowId, flow)
  return flow
}

function startResponse(flow: MockFlowState): LoginStartResponse {
  return {
    flowId: flow.flowId,
    variant: flow.variant,
    qrImageDataUrl: MOCK_QR_PNG_DATA_URL,
    expiresAt: new Date(flow.expiresAt).toISOString(),
    pollIntervalMs: state.pollIntervalMs,
  }
}

function createAccountFromFlow(flow: MockFlowState): Account {
  const createdAt = nowIso()
  const index = state.accounts.length + 1
  const account: Account = {
    id: nextId('acc_mock'),
    variant: flow.variant,
    nickname: flow.variant === 'cn' ? `扫码账号 ${index}` : `QR account ${index}`,
    uidMasked: `u***${(7000 + index).toString()}`,
    status: 'active',
    tokenExpiresAt: new Date(nowMs() + days(7)).toISOString(),
    credits: null,
    lastCheckinAt: null,
    createdAt,
    updatedAt: createdAt,
  }
  state.accounts.push(account)
  return account
}

function advanceFlow(flow: MockFlowState): void {
  if (flow.status === 'expired' || flow.status === 'cancelled' || flow.status === 'error') return
  if (flow.status === 'confirmed') return
  if (nowMs() > flow.expiresAt) {
    flow.status = 'expired'
    flow.error = '二维码已过期'
    return
  }

  const sequenceIndex = Math.min(flow.polls, state.loginSequence.length - 1)
  const next = state.loginSequence[sequenceIndex] ?? 'pending'
  flow.polls += 1

  if (next === 'confirmed') {
    const account = createAccountFromFlow(flow)
    flow.accountId = account.id
    flow.status = 'confirmed'
    return
  }

  flow.status = next
  if (next === 'error') flow.error = '上游返回错误（mock）'
  if (next === 'expired') flow.error = '二维码已过期'
}

function flowResponse(flow: MockFlowState): LoginFlow {
  const account = flow.accountId ? findAccount(flow.accountId) : null
  return {
    flowId: flow.flowId,
    status: flow.status,
    account: flow.status === 'confirmed' ? (account ?? null) : null,
    error: flow.error,
  }
}

function handleGetFlow(flowId: string): MockResult {
  const flow = state.flows.get(flowId)
  if (!flow) {
    return { status: 404, body: errorBody('flow_not_found', '登录流程不存在') }
  }
  const shouldAdvance = !isTerminalFlowStatus(flow.status) && flow.status !== 'confirmed'
  if (shouldAdvance) advanceFlow(flow)
  return { status: 200, body: flowResponse(flow) }
}

function handleStartLogin(body: unknown): MockResult {
  const variant = (body as { variant?: Variant } | undefined)?.variant
  if (variant !== 'cn' && variant !== 'ai') {
    return { status: 422, body: errorBody('invalid_request', 'variant 必须是 cn 或 ai') }
  }
  const flow = startFlow(variant)
  return { status: 200, body: startResponse(flow) }
}

function handleCancelFlow(flowId: string): MockResult {
  const flow = state.flows.get(flowId)
  if (!flow) {
    return { status: 404, body: errorBody('flow_not_found', '登录流程不存在') }
  }
  if (flow.status === 'confirmed') {
    return { status: 409, body: errorBody('flow_expired', '登录已完成，无法取消') }
  }
  flow.status = 'cancelled'
  return { status: 200, body: { flowId, status: 'cancelled' } }
}

function handleDeleteAccount(accountId: string): MockResult {
  const account = findAccount(accountId)
  if (!account) {
    return { status: 404, body: errorBody('account_not_found', '账号不存在') }
  }
  for (const jobState of state.jobs.values()) {
    if (!isTerminalJobStatus(jobState.job.status) && jobState.accountIds.includes(accountId)) {
      return { status: 409, body: errorBody('account_busy', '账号有进行中的任务') }
    }
  }
  state.accounts = state.accounts.filter((item) => item.id !== accountId)
  return { status: 204, body: null }
}

function handleRefreshOne(accountId: string): MockResult {
  const account = findAccount(accountId)
  if (!account) {
    return { status: 404, body: errorBody('account_not_found', '账号不存在') }
  }
  for (const jobState of state.jobs.values()) {
    if (
      !isTerminalJobStatus(jobState.job.status) &&
      jobState.job.type === 'credits.refresh' &&
      jobState.job.total === 1 &&
      jobState.accountIds[0] === accountId
    ) {
      return { status: 200, body: { jobId: jobState.job.id } satisfies JobAccepted }
    }
  }
  const jobState = createJob([accountId], 'credits.refresh')
  return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
}

function handleCheckinOne(accountId: string): MockResult {
  const account = findAccount(accountId)
  if (!account) {
    return { status: 404, body: errorBody('account_not_found', '账号不存在') }
  }
  for (const jobState of state.jobs.values()) {
    if (
      !isTerminalJobStatus(jobState.job.status) &&
      jobState.job.type === 'checkin.run' &&
      jobState.job.total === 1 &&
      jobState.accountIds[0] === accountId
    ) {
      return { status: 200, body: { jobId: jobState.job.id } satisfies JobAccepted }
    }
  }
  const jobState = createJob([accountId], 'checkin.run')
  return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
}

function handleCheckinAll(): MockResult {
  const accountIds = state.accounts.map((account) => account.id)
  // 重复提交返回同一个进行中的 jobId（200 而不是新建 202）
  for (const jobState of state.jobs.values()) {
    if (isTerminalJobStatus(jobState.job.status) || jobState.job.type !== 'checkin.run') continue
    if (
      jobState.accountIds.length === accountIds.length &&
      accountIds.every((accountId) => jobState.accountIds.includes(accountId))
    ) {
      return { status: 200, body: { jobId: jobState.job.id } satisfies JobAccepted }
    }
  }
  const jobState = createJob(accountIds, 'checkin.run')
  return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
}

function handleGetSettings(): MockResult {
  return { status: 200, body: structuredClone(state.settings) }
}

/** 只接受 {enabled?, times?}，times 为 "HH:MM" 且最多 6 个；返回规范化后的局部对象。 */
function normalizeSchedule(raw: unknown): Partial<ScheduleTimes> | string {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return '调度配置必须是对象'
  const candidate = raw as { enabled?: unknown; times?: unknown }
  const result: Partial<ScheduleTimes> = {}

  if (candidate.enabled !== undefined) {
    if (typeof candidate.enabled !== 'boolean') return 'enabled 必须是布尔值'
    result.enabled = candidate.enabled
  }

  if (candidate.times !== undefined) {
    if (!Array.isArray(candidate.times)) return 'times 必须是数组'
    const times: string[] = []
    for (const item of candidate.times) {
      if (typeof item !== 'string' || !TIME_PATTERN.test(item)) {
        return 'times 只能包含 HH:MM 格式的字符串'
      }
      times.push(item)
    }
    const unique = [...new Set(times)].sort((left, right) => left.localeCompare(right))
    if (unique.length === 0) return 'times 必须是非空数组'
    if (unique.length > MAX_TIMES_PER_SCHEDULE) return `times 最多 ${MAX_TIMES_PER_SCHEDULE} 个`
    result.times = unique
  }

  if (Object.keys(result).length === 0) return '调度配置至少要包含 enabled 或 times'
  return result
}

/** 范围与后端 settings_store 一致：cacheTtlSec 0-3600，staleSec 60-86400。 */
function validateSeconds(
  value: unknown,
  field: string,
  minimum: number,
  maximum: number,
): number | string {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < minimum || value > maximum) {
    return `${field} 必须在 ${minimum}..${maximum} 之间`
  }
  return value
}

function handlePutSettings(body: unknown): MockResult {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) {
    return { status: 422, body: errorBody('invalid_request', '请求体必须是对象') }
  }
  const patch = body as Record<string, unknown>
  for (const key of Object.keys(patch)) {
    if (key !== 'scheduler' && key !== 'credits' && key !== 'autoRotate') {
      return { status: 422, body: errorBody('invalid_request', `未知字段 ${key}`) }
    }
  }

  const next = structuredClone(state.settings)
  const scheduleKinds: ScheduleKind[] = ['checkin', 'keepalive', 'active']

  if (patch.scheduler !== undefined) {
    if (typeof patch.scheduler !== 'object' || patch.scheduler === null) {
      return { status: 422, body: errorBody('invalid_request', 'scheduler 必须是对象') }
    }
    const schedulerPatch = patch.scheduler as Record<string, unknown>
    for (const key of Object.keys(schedulerPatch)) {
      if (!scheduleKinds.includes(key as ScheduleKind)) {
        return { status: 422, body: errorBody('invalid_request', `scheduler.${key} 未知`) }
      }
    }
    for (const kind of scheduleKinds) {
      const value = schedulerPatch[kind]
      if (value === undefined) continue
      const parsed = normalizeSchedule(value)
      if (typeof parsed === 'string') {
        return { status: 422, body: errorBody('invalid_request', `scheduler.${kind}.${parsed}`) }
      }
      next.scheduler[kind] = { ...next.scheduler[kind], ...parsed }
    }
  }

  if (patch.credits !== undefined) {
    if (typeof patch.credits !== 'object' || patch.credits === null) {
      return { status: 422, body: errorBody('invalid_request', 'credits 必须是对象') }
    }
    const creditsPatch = patch.credits as Record<string, unknown>
    for (const key of Object.keys(creditsPatch)) {
      if (key !== 'cacheTtlSec' && key !== 'staleSec' && key !== 'autoRefreshMinutes') {
        return { status: 422, body: errorBody('invalid_request', `credits.${key} 未知`) }
      }
    }
    if (creditsPatch.cacheTtlSec !== undefined) {
      const value = validateSeconds(creditsPatch.cacheTtlSec, 'credits.cacheTtlSec', 0, 3_600)
      if (typeof value === 'string') {
        return { status: 422, body: errorBody('invalid_request', value) }
      }
      next.credits.cacheTtlSec = value
    }
    if (creditsPatch.staleSec !== undefined) {
      const value = validateSeconds(creditsPatch.staleSec, 'credits.staleSec', 60, 86_400)
      if (typeof value === 'string') {
        return { status: 422, body: errorBody('invalid_request', value) }
      }
      next.credits.staleSec = value
    }
    if (creditsPatch.autoRefreshMinutes !== undefined) {
      const value = validateSeconds(
        creditsPatch.autoRefreshMinutes,
        'credits.autoRefreshMinutes',
        0,
        1_440,
      )
      if (typeof value === 'string') {
        return { status: 422, body: errorBody('invalid_request', value) }
      }
      next.credits.autoRefreshMinutes = value
    }
  }

  if (patch.autoRotate !== undefined) {
    if (typeof patch.autoRotate !== 'object' || patch.autoRotate === null) {
      return { status: 422, body: errorBody('invalid_request', 'autoRotate 必须是对象', { field: 'autoRotate' }) }
    }
    const raw = patch.autoRotate as Record<string, unknown>
    for (const key of Object.keys(raw)) {
      if (!['enabled', 'strategy', 'intervalMinutes', 'target', 'switchWhenRunning'].includes(key)) {
        return { status: 422, body: errorBody('invalid_request', `autoRotate 含未知字段：${key}`, { field: `autoRotate.${key}` }) }
      }
    }
    const rotate = {
      ...(next.autoRotate ?? { enabled: false, strategy: 'soonest', intervalMinutes: 30, target: 'cli', switchWhenRunning: false }),
    }
    if (raw.enabled !== undefined) {
      if (typeof raw.enabled !== 'boolean') {
        return { status: 422, body: errorBody('invalid_request', 'autoRotate.enabled 必须是布尔值', { field: 'autoRotate.enabled' }) }
      }
      rotate.enabled = raw.enabled
    }
    if (raw.strategy !== undefined) {
      if (raw.strategy !== 'soonest' && raw.strategy !== 'richest') {
        return { status: 422, body: errorBody('invalid_request', 'autoRotate.strategy 只能是 soonest/richest', { field: 'autoRotate.strategy' }) }
      }
      rotate.strategy = raw.strategy
    }
    if (raw.switchWhenRunning !== undefined) {
      if (typeof raw.switchWhenRunning !== 'boolean') {
        return { status: 422, body: errorBody('invalid_request', 'autoRotate.switchWhenRunning 必须是布尔值', { field: 'autoRotate.switchWhenRunning' }) }
      }
      rotate.switchWhenRunning = raw.switchWhenRunning
    }

    if (raw.intervalMinutes !== undefined) {
      const value = raw.intervalMinutes
      if (typeof value !== 'number' || !Number.isInteger(value) || value < 5 || value > 1440) {
        return { status: 422, body: errorBody('invalid_request', 'autoRotate.intervalMinutes 必须在 5..1440 之间', { field: 'autoRotate.intervalMinutes' }) }
      }
      rotate.intervalMinutes = value
    }
    if (raw.target !== undefined && raw.target !== 'cli') {
      return { status: 422, body: errorBody('invalid_request', 'autoRotate.target 目前只支持 cli', { field: 'autoRotate.target' }) }
    }
    next.autoRotate = rotate as Settings['autoRotate']
  }

  state.settings = next
  return { status: 200, body: structuredClone(next) }
}

function handleListCheckinLogs(search: URLSearchParams): MockResult {
  const accountId = search.get('accountId') || undefined
  const limitRaw = Number(search.get('limit') ?? 50)
  const limit = Number.isFinite(limitRaw) ? Math.min(Math.max(Math.trunc(limitRaw), 1), 500) : 50

  let logs = [...state.checkinLogs].sort((left, right) => right.id - left.id)
  if (accountId) logs = logs.filter((log) => log.accountId === accountId)

  const body: CheckinLogsResponse = {
    logs: logs.slice(0, limit).map((log) => structuredClone(log)),
  }
  return { status: 200, body }
}

function handleGetJob(jobId: string): MockResult {
  const jobState = state.jobs.get(jobId)
  if (!jobState) {
    return { status: 404, body: errorBody('invalid_request', '任务不存在') }
  }
  advanceJob(jobState)
  // 克隆一份，模拟真实后端的“每次响应都是新对象”，避免调用方依赖对象引用
  return { status: 200, body: structuredClone(jobState.job) }
}

function handleListJobs(search: URLSearchParams): MockResult {
  const limit = Number(search.get('limit') ?? 20)
  const statusFilter = search.get('status')
  const jobs = [...state.jobs.values()]
    .map((jobState) => structuredClone(jobState.job))
    .filter((job) => (statusFilter ? job.status === statusFilter : true))
    .sort((left, right) => right.createdAt.localeCompare(left.createdAt))
  const body: JobsResponse = { jobs: jobs.slice(0, Number.isFinite(limit) ? limit : 20) }
  return { status: 200, body }
}

const SWITCH_TARGETS = ['workbuddy', 'ide', 'cli', 'vscode', 'jetbrains', 'all']
const LOGOUT_TARGETS = ['workbuddy', 'ide', 'cli', 'vscode', 'jetbrains']
const SESSION_CLIENTS: SessionsClient[] = ['workbuddy', 'ide', 'vscode']

function sidecarGuard(): MockResult | null {
  if (!state.sidecarDown) return null
  return { status: 503, body: errorBody('sidecar_unavailable', 'sidecar 未运行（mock 模拟）') }
}

/** 确定性生成会话列表；按 client+account 缓存，保证多次请求 id 稳定。 */
function sessionsFor(client: SessionsClient, accountId: string): SessionSummary[] {
  const cacheKey = `${client}:${accountId}`
  const cached = state.sessions.get(cacheKey)
  if (cached) return cached

  const customIds = state.sessionIds[client]
  const count = customIds ? customIds.length : (state.sessionCounts[client] ?? 0)
  const base = nowMs()
  const sessions: SessionSummary[] = Array.from({ length: count }, (_, index) => ({
    id: customIds ? customIds[index] : `s-${client}-${String(index + 1).padStart(2, '0')}`,
    title: `${client === 'workbuddy' ? 'WorkBuddy' : 'IDE'} 会话 ${index + 1}`,
    updatedAt: base - (index + 1) * 3_600_000,
    messageCount: 4 + index * 3,
    bytes: 2_048 * (index + 1),
    workspace: `proj-${(index % 3) + 1}`,
  }))
  state.sessions.set(cacheKey, sessions)
  return sessions
}

function handleClientProbe(target: string): MockResult {
  const unavailable = sidecarGuard()
  if (unavailable) return unavailable
  if (!LOGOUT_TARGETS.includes(target)) {
    return { status: 404, body: errorBody('client_not_found', '客户端不存在') }
  }
  const client = state.clients.find((entry) => entry.target === target)
  if (!client) {
    return { status: 404, body: errorBody('client_not_found', '客户端不存在') }
  }
  return { status: 200, body: { client: structuredClone(client) } }
}

function handleClientLogout(body: unknown): MockResult {
  const unavailable = sidecarGuard()
  if (unavailable) return unavailable
  if (typeof body !== 'object' || body === null) {
    return { status: 422, body: errorBody('invalid_request', '请求体必须是对象') }
  }
  const payload = body as { target?: unknown; variant?: unknown }
  const target = String(payload.target ?? '')
  if (!LOGOUT_TARGETS.includes(target)) {
    return { status: 422, body: errorBody('invalid_request', 'target 非法') }
  }
  if (payload.variant !== 'cn' && payload.variant !== 'ai') {
    return { status: 422, body: errorBody('invalid_request', 'variant 非法') }
  }
  const client = state.clients.find((entry) => entry.target === target)
  if (!client) {
    return { status: 404, body: errorBody('client_not_found', '客户端不存在') }
  }
  if (client.running && client.runningKnown) {
    return {
      status: 409,
      body: errorBody('client_running', `${target} 正在运行，请先退出应用`),
    }
  }
  // 模拟清理本机登录态：探测结果里不再有账号
  client.accountId = null
  client.accountIds = []
  return { status: 200, body: { ok: true } }
}

function handleClients(): MockResult {
  const unavailable = sidecarGuard()
  if (unavailable) return unavailable
  const body: ClientsResponse = {
    clients: state.clients.map((client) => structuredClone(client)),
    probedAt: nowIso(),
    sidecar: state.sidecarDown ? 'down' : 'ready',
  }
  return { status: 200, body }
}

function handleSwitch(body: unknown): MockResult {
  const unavailable = sidecarGuard()
  if (unavailable) return unavailable
  if (typeof body !== 'object' || body === null) {
    return { status: 422, body: errorBody('invalid_request', '请求体必须是对象') }
  }
  const payload = body as Partial<SwitchRequest>
  const target = String(payload.target ?? '')
  if (!SWITCH_TARGETS.includes(target)) {
    return { status: 422, body: errorBody('invalid_request', 'target 非法') }
  }
  const accountId = String(payload.accountId ?? '')
  if (!findAccount(accountId)) {
    return { status: 404, body: errorBody('account_not_found', '账号不存在') }
  }
  for (const jobState of state.jobs.values()) {
    if (!isTerminalJobStatus(jobState.job.status) && jobState.job.type === 'switch.run') {
      return { status: 409, body: errorBody('switch_in_progress', '已有切换任务在执行') }
    }
  }
  const jobState = createJob(
    [accountId],
    'switch.run',
    { target, accountId, restart: payload.options?.restart !== false },
    '切号中',
    100,
  )
  return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
}

function handleSessionsList(search: URLSearchParams): MockResult {
  const unavailable = sidecarGuard()
  if (unavailable) return unavailable
  const client = search.get('client') as SessionsClient | null
  const accountId = search.get('accountId') ?? ''
  if (!client || !SESSION_CLIENTS.includes(client)) {
    return { status: 422, body: errorBody('invalid_request', 'client 必须是 workbuddy 或 ide') }
  }
  if (!findAccount(accountId)) {
    return { status: 404, body: errorBody('account_not_found', '账号不存在') }
  }
  const body: SessionsResponse = {
    sessions: sessionsFor(client, accountId),
    source: { client, accountId, variant: findAccount(accountId)?.variant, roots: [] },
  }
  return { status: 200, body }
}

function handleSessionDetail(client: string, sessionId: string, search: URLSearchParams): MockResult {
  const unavailable = sidecarGuard()
  if (unavailable) return unavailable
  if (!SESSION_CLIENTS.includes(client as SessionsClient)) {
    return { status: 422, body: errorBody('invalid_request', 'client 非法') }
  }
  const accountId = search.get('accountId') ?? ''
  const session = sessionsFor(client as SessionsClient, accountId).find((item) => item.id === sessionId)
  if (!session) {
    return { status: 404, body: errorBody('session_not_found', '会话不存在') }
  }
  const detail: SessionDetail = {
    ...structuredClone(session),
    firstUserMessage: `这是 ${session.title} 的首条用户消息摘要（mock，仅详情接口返回）。`,
  }
  return { status: 200, body: detail }
}

function handleCopySessions(body: unknown): MockResult {
  const unavailable = sidecarGuard()
  if (unavailable) return unavailable
  if (typeof body !== 'object' || body === null) {
    return { status: 422, body: errorBody('invalid_request', '请求体必须是对象') }
  }
  const payload = body as {
    client?: SessionsClient
    fromAccountId?: string
    toAccountId?: string
    sessionIds?: string[]
    options?: { restart?: boolean }
  }
  if (!payload.client || !SESSION_CLIENTS.includes(payload.client)) {
    return { status: 422, body: errorBody('invalid_request', 'client 必须是 workbuddy 或 ide') }
  }
  const fromAccountId = String(payload.fromAccountId ?? '')
  const toAccountId = String(payload.toAccountId ?? '')
  if (!findAccount(fromAccountId) || !findAccount(toAccountId)) {
    return { status: 404, body: errorBody('account_not_found', '账号不存在') }
  }
  if (fromAccountId === toAccountId) {
    return { status: 422, body: errorBody('invalid_request', '源账号与目标账号不能相同') }
  }
  const sessionIds = Array.isArray(payload.sessionIds) ? payload.sessionIds : []
  if (sessionIds.length === 0) {
    return { status: 422, body: errorBody('invalid_request', 'sessionIds 不能为空') }
  }
  for (const jobState of state.jobs.values()) {
    if (!isTerminalJobStatus(jobState.job.status) && jobState.job.type === 'session.copy') {
      return { status: 409, body: errorBody('session_copy_in_progress', '已有会话复制任务在执行') }
    }
  }
  const jobState = createJob(
    [fromAccountId, toAccountId],
    'session.copy',
    { client: payload.client, fromAccountId, toAccountId, sessionIds },
    '复制会话中',
    100,
  )
  return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
}

function handleTokenStats(
  stateRef: MockState,
  path: string,
  url: URL,
  method: string,
): MockResult {
  const stats = stateRef.tokenStats
  if (path === '/api/token-stats/status' && method === 'GET') {
    return { status: 200, body: tokenStatsStatusPayload(stats) }
  }
  if (path === '/api/token-stats/overview' && method === 'GET') {
    return { status: 200, body: tokenStatsOverviewPayload(stats, Number(url.searchParams.get('days') ?? 30) || 30) }
  }
  if (path === '/api/token-stats/daily' && method === 'GET') {
    return { status: 200, body: tokenStatsDailyPayload(stats, Number(url.searchParams.get('days') ?? 30) || 30) }
  }
  if (path === '/api/token-stats/sessions' && method === 'GET') {
    return { status: 200, body: tokenStatsSessionsPayload(stats, Number(url.searchParams.get('limit') ?? 50) || 50) }
  }
  if (path === '/api/token-stats/projects' && method === 'GET') {
    return { status: 200, body: tokenStatsProjectsPayload(stats, Number(url.searchParams.get('limit') ?? 20) || 20) }
  }
  if (path === '/api/token-stats/refresh' && method === 'POST') {
    if (stats.scanning) {
      return { status: 409, body: errorBody('scan_in_progress', '正在扫描，请等待完成') }
    }
    for (const jobState of stateRef.jobs.values()) {
      if (!isTerminalJobStatus(jobState.job.status) && jobState.job.type === 'tokenstats.scan') {
        return { status: 200, body: { jobId: jobState.job.id } satisfies JobAccepted }
      }
    }
    stats.scanning = true
    const jobState = createJob([], 'tokenstats.scan', undefined, '扫描本地会话', 100)
    return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
  }
  return { status: 404, body: errorBody('not_found', '未知 token-stats 路径') }
}

function handleGetAutostart(): MockResult {
  return { status: 200, body: structuredClone(state.autostart) }
}

function handlePutAutostart(body: unknown): MockResult {
  if (state.autostartFails) {
    return { status: 500, body: errorBody('autostart_failed', '写入登录项失败') }
  }
  if (!state.autostart.supported) {
    return { status: 422, body: errorBody('autostart_unsupported', '仅 Windows 支持开机自启') }
  }
  if (typeof body !== 'object' || body === null || typeof (body as { enabled?: unknown }).enabled !== 'boolean') {
    return { status: 422, body: errorBody('invalid_request', 'enabled 必须是布尔值') }
  }
  const enabled = (body as { enabled: boolean }).enabled
  state.autostart = { ...state.autostart, enabled, detail: '' }
  return { status: 200, body: structuredClone(state.autostart) }
}

function handleExportAccounts(url: URL): MockResult {
  const includeSecrets = url.searchParams.get('includeSecrets') === 'true'
  const confirm = url.searchParams.get('confirm') === 'true'
  const accountId = url.searchParams.get('accountId') || ''
  if (includeSecrets && !confirm) {
    return { status: 400, body: errorBody('confirm_required', '导出凭据必须同时传 confirm=true') }
  }
  let accounts = state.accounts
  if (accountId) {
    accounts = accounts.filter((item) => item.id === accountId)
    if (accounts.length === 0) {
      return { status: 404, body: errorBody('account_not_found', '账号不存在') }
    }
  }
  return {
    status: 200,
    body: {
      version: 1,
      exportedAt: nowIso(),
      accounts: accounts.map((account) => ({
        variant: account.variant,
        uid: `mock-uid-${account.id}`,
        nickname: account.nickname,
        tokenExpiresAt: account.tokenExpiresAt,
        ...(includeSecrets
          ? {
              secrets: {
                access_token: `mock-access-${account.id}`,
                refresh_token: `mock-refresh-${account.id}`,
                expires_at: account.tokenExpiresAt,
                uid: `mock-uid-${account.id}`,
                domain: '',
              },
            }
          : {}),
      })),
    },
  }
}

function handleImportAccounts(body: unknown): MockResult {
  const payload = (body ?? {}) as { accounts?: unknown; dryRun?: unknown; overwrite?: unknown }
  const items = Array.isArray(payload.accounts) ? payload.accounts : []
  const dryRun = payload.dryRun !== false
  const overwrite = payload.overwrite === true
  const results: Array<Record<string, unknown>> = []
  const summary = { create: 0, update: 0, skip: 0, invalid: 0 }
  items.forEach((raw, index) => {
    const item = (raw ?? {}) as Record<string, unknown>
    const variant = item.variant
    const secrets = item.secrets as Record<string, unknown> | undefined
    const uid = typeof item.uid === 'string' ? item.uid : ''
    if ((variant !== 'cn' && variant !== 'ai') || !uid || !secrets?.access_token) {
      summary.invalid += 1
      results.push({
        index,
        variant: typeof variant === 'string' ? variant : '',
        uidMasked: uid ? `***${uid.slice(-4)}` : '',
        status: 'invalid',
        reason: '缺少 variant/uid/secrets.access_token',
        accountId: null,
      })
      return
    }
    const exists = state.accounts.some((a) => a.uidMasked.endsWith(uid.slice(-4)))
    if (exists && !overwrite) {
      summary.skip += 1
      results.push({
        index,
        variant,
        uidMasked: `***${uid.slice(-4)}`,
        status: 'skip',
        reason: '账号已存在（overwrite=false）',
        accountId: null,
      })
      return
    }
    const status = exists ? 'update' : 'create'
    summary[status] += 1
    if (!dryRun && status === 'create' && state.accounts[0]) {
      const template = state.accounts[0]
      const account = {
        ...structuredClone(template),
        id: `acc_mock_import_${state.accounts.length + 1}`,
        variant: variant as Variant,
        nickname: typeof item.nickname === 'string' && item.nickname ? item.nickname : uid.slice(-8),
        uidMasked: `***${uid.slice(-4)}`,
        status: 'active' as const,
        credits: null,
        createdAt: nowIso(),
        updatedAt: nowIso(),
      }
      state.accounts = [...state.accounts, account]
    }
    results.push({
      index,
      variant,
      uidMasked: `***${uid.slice(-4)}`,
      status,
      reason: '',
      accountId: null,
    })
  })
  return { status: 200, body: { dryRun, overwrite, results, summary } }
}

function handleTokenAccount(body: unknown): MockResult {
  const payload = (body ?? {}) as { token?: unknown; variant?: unknown; nickname?: unknown }
  const token = typeof payload.token === 'string' ? payload.token.trim() : ''
  if (token.length < 10) {
    return { status: 422, body: errorBody('invalid_token', '不是合法的 JWT') }
  }
  if (token.includes('expired')) {
    return { status: 422, body: errorBody('token_expired', 'Token 已过期，请重新获取') }
  }
  const variant: Variant = payload.variant === 'ai' ? 'ai' : 'cn'
  const nickname =
    typeof payload.nickname === 'string' && payload.nickname.trim()
      ? payload.nickname.trim()
      : '官方 Token 账号'
  const template = state.accounts[0]
  const account = {
    ...structuredClone(template),
    id: `acc_mock_token_${state.accounts.length + 1}`,
    variant,
    nickname,
    uidMasked: '***token',
    status: 'active' as const,
    credits: null,
    tokenExpiresAt: nowIso(),
    createdAt: nowIso(),
    updatedAt: nowIso(),
  }
  state.accounts = [...state.accounts, account]
  return {
    status: 200,
    body: { account, created: true, hasRefreshToken: false },
  }
}

function handleRequest(request: MockRequest): MockResult {
  const url = new URL(request.path, 'http://mock.local')
  const path = url.pathname
  const method = request.method.toUpperCase()

  if (method === 'GET' && path === '/api/health') {
    const body: Health = {
      ok: true,
      version: '0.1.0-mock',
      uptimeSec: Math.floor((nowMs() - state.startedAt) / 1000),
      sidecar: state.sidecarDown ? 'down' : 'ready',
    }
    return { status: 200, body }
  }

  if (path === '/api/accounts/export' && method === 'GET') {
    return handleExportAccounts(url)
  }

  if (path === '/api/accounts/import' && method === 'POST') {
    return handleImportAccounts(request.body)
  }

  if (path === '/api/accounts/token' && method === 'POST') {
    return handleTokenAccount(request.body)
  }

  if (path === '/api/accounts' && method === 'GET') {
    const body: AccountsSnapshot = {
      accounts: state.accounts.map((account) => structuredClone(account)),
      snapshotAt: nowIso(),
    }
    return { status: 200, body }
  }

  if (path === '/api/accounts/credits/refresh' && method === 'POST') {
    const jobState = createJob(state.accounts.map((account) => account.id), 'credits.refresh')
    return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
  }

  if (path === '/api/accounts/checkin' && method === 'POST') {
    return handleCheckinAll()
  }

  if (path === '/api/settings') {
    if (method === 'GET') return handleGetSettings()
    if (method === 'PUT') return handlePutSettings(request.body)
  }

  if (path === '/api/system/autostart') {
    if (method === 'GET') return handleGetAutostart()
    if (method === 'PUT') return handlePutAutostart(request.body)
  }

  if (path === '/api/checkin/logs' && method === 'GET') {
    return handleListCheckinLogs(url.searchParams)
  }

  if (path === '/api/checkin/status' && method === 'GET') {
    return {
      status: 200,
      body: {
        accounts: state.accounts.map((account) => ({
          accountId: account.id,
          variant: account.variant,
          checkedInToday: Boolean(account.checkedInToday),
          supported: account.variant === 'cn',
          source: 'upstream',
          message: account.variant === 'cn' ? '' : '国际版无签到体系',
        })),
        probedAt: nowIso(),
      },
    }
  }

  if (path === '/api/clients' && method === 'GET') {
    return handleClients()
  }

  if (path === '/api/clients/logout' && method === 'POST') {
    return handleClientLogout(request.body)
  }

  const clientProbeMatch = /^\/api\/clients\/([^/]+)$/.exec(path)
  if (clientProbeMatch && method === 'GET') {
    return handleClientProbe(decodeURIComponent(clientProbeMatch[1]))
  }

  if (path === '/api/rate-limits' && method === 'GET') {
    return {
      status: 200,
      body: {
        scannedAt: state.rateLimitScannedAt,
        source: 'gateway',
        accounts: state.rateLimits,
      },
    }
  }

  if (path === '/api/switch' && method === 'POST') {
    return handleSwitch(request.body)
  }

  if (path === '/api/sessions' && method === 'GET') {
    return handleSessionsList(url.searchParams)
  }

  if (path === '/api/sessions/copy' && method === 'POST') {
    return handleCopySessions(request.body)
  }

  const sessionDetailMatch = /^\/api\/sessions\/([^/]+)\/([^/]+)$/.exec(path)
  if (sessionDetailMatch && method === 'GET') {
    return handleSessionDetail(
      decodeURIComponent(sessionDetailMatch[1]),
      decodeURIComponent(sessionDetailMatch[2]),
      url.searchParams,
    )
  }

  if (path === '/api/jobs' && method === 'GET') {
    return handleListJobs(url.searchParams)
  }

  const jobMatch = /^\/api\/jobs\/([^/]+)$/.exec(path)
  if (jobMatch && method === 'GET') {
    return handleGetJob(decodeURIComponent(jobMatch[1]))
  }

  if (path === '/api/auth/login/start' && method === 'POST') {
    return handleStartLogin(request.body)
  }

  const flowMatch = /^\/api\/auth\/login\/([^/]+)$/.exec(path)
  if (flowMatch && method === 'GET') {
    return handleGetFlow(decodeURIComponent(flowMatch[1]))
  }

  const cancelMatch = /^\/api\/auth\/login\/([^/]+)\/cancel$/.exec(path)
  if (cancelMatch && method === 'POST') {
    return handleCancelFlow(decodeURIComponent(cancelMatch[1]))
  }

  const refreshMatch = /^\/api\/accounts\/([^/]+)\/credits\/refresh$/.exec(path)
  if (refreshMatch && method === 'POST') {
    return handleRefreshOne(decodeURIComponent(refreshMatch[1]))
  }

  const checkinMatch = /^\/api\/accounts\/([^/]+)\/checkin$/.exec(path)
  if (checkinMatch && method === 'POST') {
    return handleCheckinOne(decodeURIComponent(checkinMatch[1]))
  }

  const accountMatch = /^\/api\/accounts\/([^/]+)$/.exec(path)
  if (accountMatch) {
    const accountId = decodeURIComponent(accountMatch[1])
    if (method === 'GET') {
      const account = findAccount(accountId)
      if (!account) return { status: 404, body: errorBody('account_not_found', '账号不存在') }
      return { status: 200, body: structuredClone(account) }
    }
    if (method === 'DELETE') {
      return handleDeleteAccount(accountId)
    }
  }

  if (path.startsWith('/api/token-stats/')) {
    return handleTokenStats(state, path, url, method)
  }

  if (path === '/api/session-links' || path.startsWith('/api/session-links/')) {
    if (state.sidecarDown) {
      return { status: 503, body: errorBody('sidecar_unavailable', 'sidecar 未运行（mock 模拟）') }
    }
    const linkResult = handleLinksMock(state.links, request)
    if (linkResult) return linkResult
  }

  if (path === '/api/rotate/status' && method === 'GET') {
    return { status: 200, body: rotateStatusPayload(state.rotate, state.settings.autoRotate) }
  }

  if (path === '/api/rotate/run-now' && method === 'POST') {
    for (const jobState of state.jobs.values()) {
      if (!isTerminalJobStatus(jobState.job.status) && jobState.job.type === 'rotate.run') {
        return { status: 200, body: { jobId: jobState.job.id } satisfies JobAccepted }
      }
    }
    const jobState = createJob([], 'rotate.run', undefined, '轮换中', 100)
    return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
  }

  const gatewayResult = handleGatewayMock(state.gateway, request)
  if (gatewayResult) return gatewayResult

  return { status: 404, body: errorBody('invalid_request', `mock 未实现 ${method} ${path}`) }
}

export interface MockPlaygroundStream {
  status: number
  events: string[]
  body?: unknown
  chunkDelayMs: number
}

/** 测试台流式 mock：返回 SSE `data:` 负载序列，由 api 层按节奏喂给 UI。 */
export async function handleMockPlayground(
  payload: PlaygroundChatRequest,
  signal?: AbortSignal,
): Promise<MockPlaygroundStream> {
  const options = state.playground
  if (options.latencyMs && options.latencyMs > 0) {
    await new Promise((resolve) => setTimeout(resolve, options.latencyMs))
  }
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  state.requests.push({
    method: 'POST',
    path: '/api/playground/chat',
    body: structuredClone(payload),
  })
  if (state.requests.length > 50) state.requests.shift()
  const result = handlePlaygroundMock(state.gateway.models, payload, options)
  return { ...result, chunkDelayMs: options.chunkDelayMs ?? 12 }
}

/** api.ts 的唯一出入口；命中 mock 时返回等价于 HTTP 响应的 status/body。 */
export async function handleMockRequest(request: MockRequest): Promise<MockResult> {
  state.requests.push({ method: request.method, path: request.path, body: structuredClone(request.body) })
  if (state.requests.length > 50) state.requests.shift()
  if (state.latencyMs > 0) {
    await new Promise((resolve) => setTimeout(resolve, state.latencyMs))
  }
  const targetMatch = /^\/api\/clients\/([^/]+)$/.exec(request.path)
  const target = targetMatch ? decodeURIComponent(targetMatch[1]) : ''
  const extraLatency =
    request.method === 'GET' && LOGOUT_TARGETS.includes(target)
      ? (state.clientLatencies[target] ?? 0)
      : 0
  if (extraLatency > 0) {
    await new Promise((resolve) => setTimeout(resolve, extraLatency))
  }
  return handleRequest(request)
}
