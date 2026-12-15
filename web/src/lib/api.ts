import { isMockEnabled, handleMockRequest } from './mock'
import type {
  Account,
  AccountsSnapshot,
  AccountsExport,
  AccountsImportResult,
  AccountExportItem,
  TokenAccountResponse,
  ApiErrorBody,
  CheckinLogsResponse,
  AutostartPatch,
  AutostartStatus,
  CheckinStatusResponse,
  ClientLogoutRequest,
  ClientLogoutResponse,
  ClientProbeResponse,
  ClientsResponse,
  GatewayProtocol,
  GatewaySettings,
  GatewaySettingsPatch,
  Health,
  Job,
  JobAccepted,
  JobStatus,
  JobsResponse,
  KeyCreateRequest,
  KeySecretResponse,
  KeysResponse,
  KeyUpdateRequest,
  KeyUsageResponse,
  LinkSyncRequest,
  LinkSyncResponse,
  LogsResponse,
  ModelsResponse,
  RateLimitsResponse,
  RotateStatus,
  StatsDailyResponse,
  StatsHourlyResponse,
  StatsKeysResponse,
  StatsModelsResponse,
  StatsOverviewResponse,
  SessionLinksResponse,
  TokenDailyResponse,
  TokenOverviewResponse,
  TokenProjectsResponse,
  TokenSessionsResponse,
  TokenStatsStatus,
  LoginFlow,
  LoginStartRequest,
  LoginStartResponse,
  SessionCopyRequest,
  SessionDetail,
  SessionsClient,
  SessionsResponse,
  Settings,
  SettingsPatch,
  SwitchRequest,
  Variant,
} from './types'

/**
 * 类型化 API 客户端（契约 v1，docs/API_CONTRACT.md）。
 *
 * - 只走相对路径 `/api/*`，开发期由 vite proxy 转发到 127.0.0.1:7870，生产由主服务同源托管。
 * - `VITE_MOCK=1` 时改由 lib/mock.ts 应答，签名与真实后端一致。
 * - 错误统一转成 ApiError（status + code + message），UI 直接展示 message，不解析原始报文。
 * - 永远不打印、不渲染任何凭据；页面上的账号信息只有 nickname / uidMasked。
 */

const API_BASE = (import.meta.env.VITE_API_BASE ?? '').replace(/\/+$/, '')
const ADMIN_TOKEN_STORAGE_KEY = 'ofa.adminToken'

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details?: Record<string, unknown>

  constructor(status: number, code: string, message: string, details?: Record<string, unknown>) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
  }
}

type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

interface RequestOptions {
  method?: HttpMethod
  body?: unknown
  signal?: AbortSignal
}

/**
 * 管理端 token 只用于附加 Authorization 头，不参与渲染。
 *
 * 存放位置：**sessionStorage**（键 `ofa.adminToken`）——关闭标签页即失效，
 * 不写 localStorage；已有的 localStorage 旧值不会自动迁移（用户需重新输入）。
 */
export function getAdminToken(): string | null {
  try {
    const token = sessionStorage.getItem(ADMIN_TOKEN_STORAGE_KEY)
    return token && token.length > 0 ? token : null
  } catch {
    return null
  }
}

export function setAdminToken(token: string | null): void {
  try {
    if (token) sessionStorage.setItem(ADMIN_TOKEN_STORAGE_KEY, token)
    else sessionStorage.removeItem(ADMIN_TOKEN_STORAGE_KEY)
  } catch {
    /* 隐私模式忽略 */
  }
}

function isApiErrorBody(payload: unknown): payload is ApiErrorBody {
  if (typeof payload !== 'object' || payload === null) return false
  const candidate = (payload as { error?: unknown }).error
  if (typeof candidate !== 'object' || candidate === null) return false
  return typeof (candidate as { code?: unknown }).code === 'string'
}

function toApiError(status: number, payload: unknown): ApiError {
  if (isApiErrorBody(payload)) {
    const { code, message, details } = payload.error
    return new ApiError(status, code, message || `请求失败（HTTP ${status}）`, details)
  }
  return new ApiError(status, 'http_error', `请求失败（HTTP ${status}）`)
}

async function readJsonResponse(response: Response): Promise<unknown> {
  if (response.status === 204) return null
  const text = await response.text()
  if (text.length === 0) return null
  try {
    return JSON.parse(text) as unknown
  } catch {
    return null
  }
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? 'GET'
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (options.body !== undefined) headers['Content-Type'] = 'application/json'
  const token = getAdminToken()
  if (token) headers.Authorization = `Bearer ${token}`

  let status: number
  let payload: unknown

  if (isMockEnabled()) {
    const result = await handleMockRequest({ method, path, body: options.body })
    status = result.status
    payload = result.body
  } else {
    let response: Response
    try {
      response = await fetch(`${API_BASE}${path}`, {
        method,
        headers,
        signal: options.signal,
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
      })
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') throw error
      throw new ApiError(0, 'network_error', '无法连接本机服务（127.0.0.1:7870）')
    }
    status = response.status
    payload = await readJsonResponse(response)
  }

  if (status >= 400) throw toApiError(status, payload)
  return payload as T
}

function toQueryString(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === '') continue
    search.set(key, String(value))
  }
  const query = search.toString()
  return query.length > 0 ? `?${query}` : ''
}

function accountPath(id: string): string {
  return `/api/accounts/${encodeURIComponent(id)}`
}

export const api = {
  /** GET /api/health —— 只读，顶栏服务状态用。 */
  health(signal?: AbortSignal): Promise<Health> {
    return request<Health>('/api/health', { signal })
  },

  /** GET /api/accounts —— 只读快照，不触发上游请求。 */
  listAccounts(signal?: AbortSignal): Promise<AccountsSnapshot> {
    return request<AccountsSnapshot>('/api/accounts', { signal })
  },

  /** GET /api/accounts/{id} */
  getAccount(id: string, signal?: AbortSignal): Promise<Account> {
    return request<Account>(accountPath(id), { signal })
  },

  /** DELETE /api/accounts/{id} */
  async deleteAccount(id: string): Promise<void> {
    await request<null>(accountPath(id), { method: 'DELETE' })
  },

  /** GET /api/accounts/export —— 导出全部或单个账号；带 secrets 需要 confirm=true。 */
  exportAccounts(params: {
    accountId?: string
    includeSecrets?: boolean
    confirm?: boolean
  }): Promise<AccountsExport> {
    const query = toQueryString({
      accountId: params.accountId,
      includeSecrets: params.includeSecrets ? 'true' : 'false',
      confirm: params.confirm ? 'true' : 'false',
    })
    return request<AccountsExport>(`/api/accounts/export${query}`)
  },

  /** POST /api/accounts/import —— 默认 dry-run；apply 时写库。 */
  importAccounts(payload: {
    accounts: AccountExportItem[] | unknown[]
    dryRun: boolean
    overwrite?: boolean
  }): Promise<AccountsImportResult> {
    return request<AccountsImportResult>('/api/accounts/import', { method: 'POST', body: payload })
  },

  /** POST /api/accounts/token —— 官方 CODEBUDDY_AUTH_TOKEN（JWT）直接落成账号。 */
  createTokenAccount(payload: {
    token: string
    variant?: Variant
    nickname?: string
  }): Promise<TokenAccountResponse> {
    return request<TokenAccountResponse>('/api/accounts/token', { method: 'POST', body: payload })
  },

  /** POST /api/auth/login/start —— 同一 variant 已存在活跃 flow 时后端返回既有 flow。 */
  startLogin(variant: Variant, signal?: AbortSignal): Promise<LoginStartResponse> {
    const body: LoginStartRequest = { variant }
    return request<LoginStartResponse>('/api/auth/login/start', {
      method: 'POST',
      body,
      signal,
    })
  },

  /** GET /api/auth/login/{flowId} */
  getLoginFlow(flowId: string, signal?: AbortSignal): Promise<LoginFlow> {
    return request<LoginFlow>(`/api/auth/login/${encodeURIComponent(flowId)}`, { signal })
  },

  /** POST /api/auth/login/{flowId}/cancel —— 已 confirmed 时 409，调用方按“无需处理”对待。 */
  async cancelLogin(flowId: string): Promise<void> {
    await request<null>(`/api/auth/login/${encodeURIComponent(flowId)}/cancel`, {
      method: 'POST',
    })
  },

  /** POST /api/accounts/{id}/credits/refresh —— 202 + jobId，进度靠轮询 job。 */
  refreshAccountCredits(id: string, signal?: AbortSignal): Promise<JobAccepted> {
    return request<JobAccepted>(`${accountPath(id)}/credits/refresh`, {
      method: 'POST',
      signal,
    })
  },

  /** POST /api/accounts/credits/refresh —— 刷新全部，job.total 为账号数。 */
  refreshAllCredits(signal?: AbortSignal): Promise<JobAccepted> {
    return request<JobAccepted>('/api/accounts/credits/refresh', { method: 'POST', signal })
  },

  /** GET /api/jobs/{id} */
  getJob(id: string, signal?: AbortSignal): Promise<Job> {
    return request<Job>(`/api/jobs/${encodeURIComponent(id)}`, { signal })
  },

  /** GET /api/jobs?status=&limit= */
  listJobs(
    params: { status?: JobStatus; limit?: number } = {},
    signal?: AbortSignal,
  ): Promise<JobsResponse> {
    const query = toQueryString({ status: params.status, limit: params.limit })
    return request<JobsResponse>(`/api/jobs${query}`, { signal })
  },

  /** GET /api/settings —— 顶层 {scheduler, credits}，不包 settings。 */
  getSettings(signal?: AbortSignal): Promise<Settings> {
    return request<Settings>('/api/settings', { signal })
  },

  /** PUT /api/settings —— 只提交要改的段/字段，返回完整配置；非法值 422。 */
  updateSettings(patch: SettingsPatch, signal?: AbortSignal): Promise<Settings> {
    return request<Settings>('/api/settings', { method: 'PUT', body: patch, signal })
  },

  /** GET /api/checkin/logs —— 只支持 accountId + limit（1..500，默认 50）。 */
  listCheckinLogs(
    params: { accountId?: string; limit?: number } = {},
    signal?: AbortSignal,
  ): Promise<CheckinLogsResponse> {
    const query = toQueryString({ accountId: params.accountId, limit: params.limit })
    return request<CheckinLogsResponse>(`/api/checkin/logs${query}`, { signal })
  },

  /* ── 网关管理面（契约 §4）──────────────────────────── */

  /** GET /api/keys */
  listKeys(params: { limit?: number } = {}, signal?: AbortSignal): Promise<KeysResponse> {
    const query = toQueryString({ limit: params.limit })
    return request<KeysResponse>(`/api/keys${query}`, { signal })
  },

  /** POST /api/keys —— 201，secret 只在此响应里出现一次。 */
  createKey(payload: KeyCreateRequest, signal?: AbortSignal): Promise<KeySecretResponse> {
    return request<KeySecretResponse>('/api/keys', { method: 'POST', body: payload, signal })
  },

  /** GET /api/keys/{id} */
  getKey(id: string, signal?: AbortSignal): Promise<KeysResponse['keys'][number]> {
    return request<KeysResponse['keys'][number]>(`/api/keys/${encodeURIComponent(id)}`, { signal })
  },

  /** PATCH /api/keys/{id} —— 只改传入字段；密钥材料字段会被后端 422。 */
  patchKey(id: string, patch: KeyUpdateRequest, signal?: AbortSignal): Promise<KeysResponse['keys'][number]> {
    return request<KeysResponse['keys'][number]>(`/api/keys/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: patch,
      signal,
    })
  },

  /** DELETE /api/keys/{id} */
  async deleteKey(id: string): Promise<void> {
    await request<unknown>(`/api/keys/${encodeURIComponent(id)}`, { method: 'DELETE' })
  },

  /** POST /api/keys/{id}/rotate —— 旧明文立即失效，新 secret 只此一次。 */
  rotateKey(id: string, signal?: AbortSignal): Promise<KeySecretResponse> {
    return request<KeySecretResponse>(`/api/keys/${encodeURIComponent(id)}/rotate`, {
      method: 'POST',
      signal,
    })
  },

  /** GET /api/keys/{id}/usage?days=30 */
  getKeyUsage(id: string, days = 30, signal?: AbortSignal): Promise<KeyUsageResponse> {
    const query = toQueryString({ days })
    return request<KeyUsageResponse>(`/api/keys/${encodeURIComponent(id)}/usage${query}`, {
      signal,
    })
  },

  /** GET /api/logs —— keyset 分页，nextCursor 为上一页最后一条 id。 */
  listLogs(
    params: {
      limit?: number
      cursor?: string
      keyId?: string
      model?: string
      status?: string
      protocol?: GatewayProtocol | ''
    } = {},
    signal?: AbortSignal,
  ): Promise<LogsResponse> {
    const query = toQueryString({
      limit: params.limit,
      cursor: params.cursor,
      keyId: params.keyId,
      model: params.model,
      status: params.status,
      protocol: params.protocol,
    })
    return request<LogsResponse>(`/api/logs${query}`, { signal })
  },

  /** GET /api/stats/overview */
  statsOverview(signal?: AbortSignal): Promise<StatsOverviewResponse> {
    return request<StatsOverviewResponse>('/api/stats/overview', { signal })
  },

  /** GET /api/stats/daily?days= */
  statsDaily(days = 14, signal?: AbortSignal): Promise<StatsDailyResponse> {
    const query = toQueryString({ days })
    return request<StatsDailyResponse>(`/api/stats/daily${query}`, { signal })
  },

  /** GET /api/stats/hourly?hours= */
  statsHourly(hours = 24, signal?: AbortSignal): Promise<StatsHourlyResponse> {
    const query = toQueryString({ hours })
    return request<StatsHourlyResponse>(`/api/stats/hourly${query}`, { signal })
  },

  /** GET /api/stats/models */
  statsModels(signal?: AbortSignal): Promise<StatsModelsResponse> {
    return request<StatsModelsResponse>('/api/stats/models', { signal })
  },

  /** GET /api/stats/keys */
  statsKeys(signal?: AbortSignal): Promise<StatsKeysResponse> {
    return request<StatsKeysResponse>('/api/stats/keys', { signal })
  },

  /** GET /api/gateway/settings —— 模型别名 + 日志保留天数。 */
  getGatewaySettings(signal?: AbortSignal): Promise<GatewaySettings> {
    return request<GatewaySettings>('/api/gateway/settings', { signal })
  },

  /** PUT /api/gateway/settings —— 部分更新；非法值 422（details.field）。 */
  updateGatewaySettings(
    patch: GatewaySettingsPatch,
    signal?: AbortSignal,
  ): Promise<GatewaySettings> {
    return request<GatewaySettings>('/api/gateway/settings', { method: 'PUT', body: patch, signal })
  },

  /* ── 本机 Token 统计（契约 §4.5）────────────────────── */

  tokenStatsStatus(signal?: AbortSignal): Promise<TokenStatsStatus> {
    return request<TokenStatsStatus>('/api/token-stats/status', { signal })
  },

  tokenStatsOverview(days: number, signal?: AbortSignal): Promise<TokenOverviewResponse> {
    const query = toQueryString({ days })
    return request<TokenOverviewResponse>(`/api/token-stats/overview${query}`, { signal })
  },

  tokenStatsDaily(days: number, signal?: AbortSignal): Promise<TokenDailyResponse> {
    const query = toQueryString({ days })
    return request<TokenDailyResponse>(`/api/token-stats/daily${query}`, { signal })
  },

  tokenStatsSessions(limit = 50, signal?: AbortSignal): Promise<TokenSessionsResponse> {
    const query = toQueryString({ limit })
    return request<TokenSessionsResponse>(`/api/token-stats/sessions${query}`, { signal })
  },

  tokenStatsProjects(limit = 20, signal?: AbortSignal): Promise<TokenProjectsResponse> {
    const query = toQueryString({ limit })
    return request<TokenProjectsResponse>(`/api/token-stats/projects${query}`, { signal })
  },

  /** POST /api/token-stats/refresh —— 202 + job（tokenstats.scan）。 */
  tokenStatsRefresh(signal?: AbortSignal): Promise<JobAccepted> {
    return request<JobAccepted>('/api/token-stats/refresh', { method: 'POST', signal })
  },

  /* ── 会话关联（M2）────────────────────────────────── */

  listSessionLinks(client?: string, signal?: AbortSignal): Promise<SessionLinksResponse> {
    const query = toQueryString({ client })
    return request<SessionLinksResponse>(`/api/session-links${query}`, { signal })
  },

  /** POST /api/session-links/{id}/sync —— 同步 HTTP，逐副本返回结果。 */
  syncSessionLink(id: string, payload: LinkSyncRequest, signal?: AbortSignal): Promise<LinkSyncResponse> {
    return request<LinkSyncResponse>(`/api/session-links/${encodeURIComponent(id)}/sync`, {
      method: 'POST',
      body: payload,
      signal,
    })
  },

  async deleteSessionLink(id: string): Promise<void> {
    await request<unknown>(`/api/session-links/${encodeURIComponent(id)}`, { method: 'DELETE' })
  },

  /* ── 自动轮换 ─────────────────────────────────────── */

  rotateStatus(signal?: AbortSignal): Promise<RotateStatus> {
    return request<RotateStatus>('/api/rotate/status', { signal })
  },

  /** POST /api/rotate/run-now —— 202 + jobId（不受 enabled 限制）。 */
  rotateRunNow(signal?: AbortSignal): Promise<JobAccepted> {
    return request<JobAccepted>('/api/rotate/run-now', { method: 'POST', signal })
  },

  /** GET /api/rate-limits —— 账号维度的模型限额台账（网关日志聚合）。 */
  listRateLimits(signal?: AbortSignal): Promise<RateLimitsResponse> {
    return request<RateLimitsResponse>('/api/rate-limits', { signal })
  },

  /** GET /api/models?refresh= —— 模型目录（refresh=true 强制探测上游）。 */
  listModels(params: { refresh?: boolean } = {}, signal?: AbortSignal): Promise<ModelsResponse> {
    const query = params.refresh ? '?refresh=true' : ''
    return request<ModelsResponse>(`/api/models${query}`, { signal })
  },

  /** GET /api/clients —— 五端探测；sidecar 不可用返回 503。 */
  listClients(signal?: AbortSignal): Promise<ClientsResponse> {
    return request<ClientsResponse>('/api/clients', { signal })
  },

  /** GET /api/system/autostart —— 当前用户级开机自启状态。 */
  getAutostart(signal?: AbortSignal): Promise<AutostartStatus> {
    return request<AutostartStatus>('/api/system/autostart', { signal })
  },

  /** PUT /api/system/autostart —— 写入/删除登录自启项；平台不支持或注册失败返回 422/500。 */
  setAutostart(payload: AutostartPatch, signal?: AbortSignal): Promise<AutostartStatus> {
    return request<AutostartStatus>('/api/system/autostart', {
      method: 'PUT',
      body: payload,
      signal,
    })
  },

  /** GET /api/clients/{target} —— 单端探测（首屏逐端亮起用）。 */
  getClientProbe(target: string, signal?: AbortSignal): Promise<ClientProbeResponse> {
    return request<ClientProbeResponse>(`/api/clients/${encodeURIComponent(target)}`, { signal })
  },

  /** POST /api/clients/logout —— 清除客户端登录态；运行中返回 409 client_running。 */
  logoutClient(
    payload: ClientLogoutRequest,
    signal?: AbortSignal,
  ): Promise<ClientLogoutResponse> {
    return request<ClientLogoutResponse>('/api/clients/logout', {
      method: 'POST',
      body: payload,
      signal,
    })
  },

  /** POST /api/switch —— 202 + jobId（switch.run）；已有任务 409，sidecar 未起 503。 */
  switchAccount(payload: SwitchRequest, signal?: AbortSignal): Promise<JobAccepted> {
    return request<JobAccepted>('/api/switch', { method: 'POST', body: payload, signal })
  },

  /** GET /api/sessions?client=&accountId= —— 会话枚举（侧车代理）。 */
  listSessions(
    params: { client: SessionsClient; accountId: string; roots?: string },
    signal?: AbortSignal,
  ): Promise<SessionsResponse> {
    const query = toQueryString({
      client: params.client,
      accountId: params.accountId,
      roots: params.roots,
    })
    return request<SessionsResponse>(`/api/sessions${query}`, { signal })
  },

  /** GET /api/sessions/{client}/{id}?accountId= —— 会话详情。 */
  getSession(
    client: SessionsClient,
    sessionId: string,
    accountId: string,
    signal?: AbortSignal,
  ): Promise<SessionDetail> {
    const query = toQueryString({ accountId })
    return request<SessionDetail>(
      `/api/sessions/${encodeURIComponent(client)}/${encodeURIComponent(sessionId)}${query}`,
      { signal },
    )
  },

  /** POST /api/sessions/copy —— 202 + jobId（session.copy）。 */
  copySessions(payload: SessionCopyRequest, signal?: AbortSignal): Promise<JobAccepted> {
    return request<JobAccepted>('/api/sessions/copy', { method: 'POST', body: payload, signal })
  },

  /** POST /api/accounts/{id}/checkin —— 202 + jobId，任务类型 checkin.run。 */
  checkinAccount(id: string, signal?: AbortSignal): Promise<JobAccepted> {
    return request<JobAccepted>(`${accountPath(id)}/checkin`, { method: 'POST', signal })
  },

  /** POST /api/accounts/checkin —— 全部账号签到，job.total 为账号数。 */
  checkinAll(signal?: AbortSignal): Promise<JobAccepted> {
    return request<JobAccepted>('/api/accounts/checkin', { method: 'POST', signal })
  },

  /** GET /api/checkin/status?probe= —— 今日签到状态；probe=true 会实时问上游。 */
  checkinStatus(probe = true, signal?: AbortSignal): Promise<CheckinStatusResponse> {
    return request<CheckinStatusResponse>(`/api/checkin/status?probe=${probe ? 'true' : 'false'}`, {
      signal,
    })
  },
}

/** 401：需要管理端 token，UI 据此展示输入框而不是泛化错误。 */
export function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401
}

/** UI 展示用错误文案；永不包含 token 或原始报文。 */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error) return error.message
  return '未知错误'
}
