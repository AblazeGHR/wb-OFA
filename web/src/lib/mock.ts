import { isTerminalFlowStatus, isTerminalJobStatus } from './format'
import { MOCK_QR_PNG_DATA_URL } from './mock-qr'
import type {
  Account,
  AccountsSnapshot,
  ApiErrorBody,
  Health,
  Job,
  JobAccepted,
  JobsResponse,
  LoginFlow,
  LoginFlowStatus,
  LoginStartResponse,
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
}

interface MockJobState {
  job: Job
  accountIds: string[]
  /** 首次轮询只回 running，让 UI 有机会显示进度。 */
  warmupTicks: number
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
  seq: number
  startedAt: number
}

const DEFAULT_POLL_INTERVAL_MS = 700
const DEFAULT_LOGIN_SEQUENCE: LoginFlowStatus[] = ['pending', 'scanned', 'confirmed']
const ACTIVE_FLOW_STATUSES: LoginFlowStatus[] = ['pending', 'scanned']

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

function errorBody(code: string, message: string): ApiErrorBody {
  return { error: { code, message } }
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
        soonestExpireAt: new Date(now + days(3)).toISOString(),
        updatedAt: new Date(now - 12_000).toISOString(),
        stale: false,
        error: null,
      },
      lastCheckinAt: new Date(now - hours(6)).toISOString(),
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
      },
      lastCheckinAt: new Date(now - days(1) - hours(2)).toISOString(),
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
      createdAt: new Date(now - days(20)).toISOString(),
      updatedAt: new Date(now - hours(3)).toISOString(),
    },
  ]
}

function createState(options: MockOptions = {}): MockState {
  return {
    accounts: (options.accounts ?? defaultAccounts()).map((account) => structuredClone(account)),
    jobs: new Map(),
    flows: new Map(),
    latencyMs: options.latencyMs ?? 120,
    pollIntervalMs: options.pollIntervalMs ?? DEFAULT_POLL_INTERVAL_MS,
    loginSequence: options.loginSequence ?? [...DEFAULT_LOGIN_SEQUENCE],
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

function nextId(prefix: string): string {
  state.seq += 1
  return `${prefix}_${state.seq.toString().padStart(4, '0')}`
}

function findAccount(id: string): Account | undefined {
  return state.accounts.find((account) => account.id === id)
}

function createJob(accountIds: string[]): MockJobState {
  const total = accountIds.length
  const id = nextId('job_mock')
  const job: Job = {
    id,
    type: 'credits.refresh',
    status: total === 0 ? 'done' : 'queued',
    progress: 0,
    total,
    message: total === 0 ? '没有需要刷新的账号' : `已排队 ${total} 个账号`,
    result: {},
    error: null,
    createdAt: nowIso(),
    updatedAt: nowIso(),
  }
  const jobState: MockJobState = { job, accountIds, warmupTicks: total === 0 ? 0 : 1 }
  state.jobs.set(id, jobState)
  return jobState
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
  }
  account.updatedAt = fetchedAt
}

function advanceJob(jobState: MockJobState): void {
  const { job } = jobState
  if (isTerminalJobStatus(job.status)) return

  if (jobState.warmupTicks > 0) {
    jobState.warmupTicks -= 1
    job.status = 'running'
    job.message = `正在刷新 0/${job.total}`
    job.updatedAt = nowIso()
    return
  }

  const progress = Math.min(job.progress + 1, job.total)
  job.progress = progress
  job.updatedAt = nowIso()

  if (progress >= job.total) {
    job.status = 'done'
    job.message = '积分刷新完成'
    job.result = { refreshed: job.total }
    for (const accountId of jobState.accountIds) {
      const account = findAccount(accountId)
      if (account) applyCreditRefresh(account)
    }
    return
  }

  job.status = 'running'
  job.message = `正在刷新 ${progress}/${job.total}`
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
      jobState.job.total === 1 &&
      jobState.accountIds[0] === accountId
    ) {
      return { status: 200, body: { jobId: jobState.job.id } satisfies JobAccepted }
    }
  }
  const jobState = createJob([accountId])
  return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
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

function handleRequest(request: MockRequest): MockResult {
  const url = new URL(request.path, 'http://mock.local')
  const path = url.pathname
  const method = request.method.toUpperCase()

  if (method === 'GET' && path === '/api/health') {
    const body: Health = {
      ok: true,
      version: '0.1.0-mock',
      uptimeSec: Math.floor((nowMs() - state.startedAt) / 1000),
      sidecar: 'down',
    }
    return { status: 200, body }
  }

  if (path === '/api/accounts' && method === 'GET') {
    const body: AccountsSnapshot = {
      accounts: state.accounts.map((account) => structuredClone(account)),
      snapshotAt: nowIso(),
    }
    return { status: 200, body }
  }

  if (path === '/api/accounts/credits/refresh' && method === 'POST') {
    const jobState = createJob(state.accounts.map((account) => account.id))
    return { status: 202, body: { jobId: jobState.job.id } satisfies JobAccepted }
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

  return { status: 404, body: errorBody('invalid_request', `mock 未实现 ${method} ${path}`) }
}

/** api.ts 的唯一出入口；命中 mock 时返回等价于 HTTP 响应的 status/body。 */
export async function handleMockRequest(request: MockRequest): Promise<MockResult> {
  if (state.latencyMs > 0) {
    await new Promise((resolve) => setTimeout(resolve, state.latencyMs))
  }
  return handleRequest(request)
}
