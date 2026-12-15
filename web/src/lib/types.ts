/**
 * API 契约类型（v1）。
 *
 * 唯一来源：docs/API_CONTRACT.md §1–§2。字段名与类型必须与契约逐字对齐，
 * 不新增客户端私有字段；契约里可为 null 的字段在这里显式标成 `| null`。
 */

export type Variant = 'cn' | 'ai'

export type AccountStatus = 'active' | 'expired' | 'need_relogin' | 'disabled'

export type JobStatus = 'queued' | 'running' | 'done' | 'error' | 'cancelled'

export type LoginFlowStatus =
  | 'pending'
  | 'scanned'
  | 'confirmed'
  | 'expired'
  | 'error'
  | 'cancelled'

export type SidecarState = 'down' | 'ready'

/** 单个积分包（后端正在实现；旧快照没有该字段时按空数组处理）。 */
export interface CreditPackage {
  remaining: number
  capacity: number
  expireAt: string | null
  label: string
  /**
   * 后端可能给字符串枚举，也可能给数字状态码（真实数据里出现过 0/3）。
   * 只有明确等于 expired/expiring 的字符串才参与判定，其余一律按 expireAt 推导。
   */
  status?: string | number | null
  /** 已用积分；缺失时用 capacity - remaining 兜底。 */
  used?: number | null
  /** 后端判定的临期标记，优先于 expireAt 推导。 */
  expiringSoon?: boolean | null
  /** 后端判定的已过期标记，优先于 expireAt 推导。 */
  expired?: boolean | null
}

/** 积分快照；契约允许 `credits` 整体为 null（从未查询）。 */
export interface Credits {
  /** 剩余积分；后端列可为 NULL。 */
  remaining: number | null
  /** 总额度；后端列可为 NULL。 */
  capacity: number | null
  soonestExpireAt: string | null
  updatedAt: string | null
  /** 超过 5 分钟未刷新；UI 显示时间而不是转圈。 */
  stale: boolean
  error: string | null
  /** 按到期时间拆分后的积分包；缺失时卡片只展示总量。 */
  packages?: CreditPackage[] | null
}

/** 账号对象，永不含 token（契约 §1）。 */
export interface Account {
  id: string
  variant: Variant
  nickname: string
  uidMasked: string
  status: AccountStatus
  tokenExpiresAt: string | null
  credits: Credits | null
  lastCheckinAt: string | null
  /** 今日是否已签到（本地 lastCheckinAt 或上游探测确认）。 */
  checkedInToday?: boolean
  createdAt: string
  updatedAt: string
}

/** GET /api/health */
export interface Health {
  ok: boolean
  version: string
  uptimeSec: number
  sidecar: SidecarState
}

/** GET /api/accounts */
export interface AccountsSnapshot {
  accounts: Account[]
  snapshotAt: string
}


export interface AccountExportItem {
  variant: Variant
  uid: string
  nickname: string
  tokenExpiresAt: string | null
  secrets?: Record<string, unknown>
}

export interface AccountsExport {
  version: number
  exportedAt: string
  accounts: AccountExportItem[]
}

export interface AccountImportResult {
  index: number
  variant: string
  uidMasked: string
  status: 'create' | 'update' | 'skip' | 'invalid'
  reason: string
  accountId: string | null
}

export interface AccountsImportResult {
  dryRun: boolean
  overwrite: boolean
  results: AccountImportResult[]
  summary: { create: number; update: number; skip: number; invalid: number }
}

export interface TokenAccountResponse {
  account: Account
  created: boolean
  hasRefreshToken: boolean
}

export interface JobError {
  code: string
  message: string
  details?: Record<string, unknown>
}

/** 进程内任务（契约 §1 Job）。`error` 可能为 null，后端也可能是纯文本消息。 */
export interface Job {
  id: string
  type: string
  status: JobStatus
  progress: number
  total: number
  message: string
  result: Record<string, unknown>
  error: JobError | string | null
  createdAt: string
  updatedAt: string
}

/** GET /api/jobs */
export interface JobsResponse {
  jobs: Job[]
}

/** POST /api/auth/login/start 请求体 */
export interface LoginStartRequest {
  variant: Variant
}

/** POST /api/auth/login/start 响应 */
export interface LoginStartResponse {
  flowId: string
  variant: Variant
  qrImageDataUrl: string
  expiresAt: string
  pollIntervalMs: number
}

/** GET /api/auth/login/{flowId} */
export interface LoginFlow {
  flowId: string
  status: LoginFlowStatus
  /** 仅在 confirmed 时出现。 */
  account?: Account | null
  error?: string | null
}

/** POST 202 响应体 */
export interface JobAccepted {
  jobId: string
}

/** 契约 §错误 的 error 对象 */
export interface ApiErrorDetail {
  code: string
  message: string
  details?: Record<string, unknown>
}

export interface ApiErrorBody {
  error: ApiErrorDetail
}

/** 三组调度任务（第二片：签到 / 保活 / 活跃）。 */
export type ScheduleKind = 'checkin' | 'keepalive' | 'active'

/** times 为 "HH:MM" 字符串，服务端保证升序去重且最多 6 个。 */
export interface ScheduleTimes {
  enabled: boolean
  times: string[]
}

export interface SchedulerSettings {
  checkin: ScheduleTimes
  keepalive: ScheduleTimes
  active: ScheduleTimes
}

export interface CreditsSettings {
  /** 积分缓存有效期（秒）。 */
  cacheTtlSec: number
  /** 超过该秒数视为过期（stale）。 */
  staleSec: number
  /** 自动刷新全部 active 账号积分的周期（分钟）；0 = 关闭。 */
  autoRefreshMinutes: number
}

export type RotateStrategy = 'soonest' | 'richest'

/** 自动轮换（目前只作用于 CodeBuddy CLI）。 */
export interface AutoRotateSettings {
  enabled: boolean
  strategy: RotateStrategy
  /** 5..1440 分钟。 */
  intervalMinutes: number
  target?: 'cli'
  /** CLI 运行中也换号：不跳过、不杀进程，新会话生效。 */
  switchWhenRunning?: boolean
}

/** GET /api/settings —— 顶层对象，不再包一层 settings。 */
export interface Settings {
  scheduler: SchedulerSettings
  credits: CreditsSettings
  autoRotate?: AutoRotateSettings
}

/** PUT /api/settings 允许只传要改的段/字段。 */
export type SettingsPatch = {
  scheduler?: Partial<Record<ScheduleKind, Partial<ScheduleTimes>>>
  credits?: Partial<CreditsSettings>
  autoRotate?: Partial<AutoRotateSettings>
}

/** 任务日志类型；旅行/抽奖/红包不在产品目标内，UI 不再提供。 */
export type CheckinKind = 'checkin' | 'active' | 'keepalive'

export type CheckinLogStatus = 'ok' | 'already' | 'failed' | 'skipped'

export interface CheckinLog {
  id: number
  accountId: string
  kind: CheckinKind
  status: CheckinLogStatus
  message: string
  createdAt: string
}

/** GET /api/checkin/logs?accountId=&limit= */
export interface CheckinLogsResponse {
  logs: CheckinLog[]
}

/** GET /api/checkin/status 的单个账号条目。 */
export interface CheckinStatusEntry {
  accountId: string
  variant: Variant
  checkedInToday: boolean
  /** 国际版没有签到体系：false 时不要显示成“未签到”。 */
  supported: boolean
  source: 'local' | 'upstream'
  message: string
}

export interface CheckinStatusResponse {
  accounts: CheckinStatusEntry[]
  probedAt: string | null
}

/** 五端客户端；`all` 只在切号目标里出现。 */
export type ClientTarget = 'workbuddy' | 'ide' | 'cli' | 'vscode' | 'jetbrains'
export type SwitchTarget = ClientTarget | 'all'

/** sidecar 探测结果（字段与 sidecar/src/probe.rs 对齐）。 */
export interface ClientProbe {
  target: string
  installed: boolean
  running: boolean
  /** false 表示当前平台拿不到进程状态，`running` 只是未知。 */
  runningKnown: boolean
  /** 单个当前账号 id（旧字段；真实后端常为 null）。 */
  accountId: string | null
  /** 该客户端里探测到的全部 OFA 账号 id；优先用它判断“当前账号”。 */
  accountIds?: string[]
  version: string | null
  /** 当前平台是否支持对该客户端切号。 */
  supported: boolean
  detail?: Record<string, unknown>
}

/** POST /api/clients/logout —— 清除某个客户端本机的登录态。 */
export interface ClientLogoutRequest {
  target: ClientTarget
  variant: Variant
}

export interface ClientLogoutResponse {
  ok: boolean
}

/** GET /api/clients/{target}（逐端探测）。 */
export interface ClientProbeResponse {
  client: ClientProbe
}

/** GET /api/clients */
export interface ClientsResponse {
  clients: ClientProbe[]
  probedAt?: string | null
  sidecar: SidecarState
}

export interface SwitchOptions {
  restart: boolean
  copySessions?: boolean
}

/** POST /api/switch；409 switch_in_progress、503 sidecar_unavailable。 */
export interface SwitchRequest {
  target: SwitchTarget
  accountId: string
  options: SwitchOptions
}

/** 会话接口当前支持的两端（主服务 model 限定 workbuddy / ide）。 */
export type SessionsClient = 'workbuddy' | 'ide' | 'vscode'

export interface SessionSummary {
  id: string
  title: string
  /** epoch 毫秒。 */
  updatedAt: number
  messageCount: number
  bytes: number
  workspace: string | null
}

export interface SessionDetail extends SessionSummary {
  /** 首条用户消息摘要（截断到 200 字符），没有则为 null。 */
  firstUserMessage: string | null
}

export interface SessionsSource {
  client: SessionsClient
  accountId: string
  uid?: string
  variant?: string
  roots?: string[]
}

/** GET /api/sessions?client=&accountId= */
export interface SessionsResponse {
  sessions: SessionSummary[]
  source: SessionsSource
  /** 索引损坏被跳过的会话数（有才返回）。 */
  skipped?: number
}

export interface SessionCopyOptions {
  restart: boolean
}

/** POST /api/sessions/copy；409 session_copy_in_progress。 */
export interface SessionCopyRequest {
  client: SessionsClient
  fromAccountId: string
  toAccountId: string
  sessionIds: string[]
  options: SessionCopyOptions
}

export type SessionCopyStatus = 'copied' | 'already' | 'error'

/** sidecar 的单个会话复制结果。 */
export interface SessionCopyItem {
  sourceId: string
  newId: string
  status: SessionCopyStatus
  error?: { code?: string; message?: string } | null
  workspace?: string | null
}

/** 关联建议：只随 job 返回，落库在下一片。 */
export interface SessionLinkSuggestion {
  client: SessionsClient
  sourceAccountId: string
  sourceSessionId?: string
  copies: Array<{ accountId: string; sessionId: string; updatedAt?: string }>
}

/* ── 网关管理面（契约 §4）──────────────────────────────── */

/** API 密钥视图：永不含 hash / 明文。 */
export interface KeyView {
  id: string
  name: string
  prefix: string
  variantLimit: Variant | null
  expiresAt: string | null
  maxIps: number | null
  ipAllowlist: string[]
  modelAllowlist: string[]
  tokenQuota: number | null
  tokensUsed: number
  remainingQuota: number | null
  disabled: boolean
  ipCount: number
  createdAt: string
  lastUsedAt: string | null
}

export interface KeysResponse {
  keys: KeyView[]
  snapshotAt: string
}

/** 明文只出现一次：创建与轮换的响应。 */
export interface KeySecretResponse {
  key: KeyView
  secret: string
}

export interface KeyCreateRequest {
  name: string
  variantLimit?: Variant | null
  expiresAt?: string | null
  maxIps?: number | null
  ipAllowlist?: string[]
  modelAllowlist?: string[]
  tokenQuota?: number | null
}

export type KeyUpdateRequest = Partial<
  Pick<
    KeyView,
    | 'name'
    | 'variantLimit'
    | 'expiresAt'
    | 'maxIps'
    | 'ipAllowlist'
    | 'modelAllowlist'
    | 'tokenQuota'
    | 'disabled'
  >
>

export interface UsageTotals {
  requests: number
  tokensIn: number
  tokensOut: number
  tokens: number
  credits: number
}

export interface UsageDailyPoint extends UsageTotals {
  day: string
}

export interface UsageModelStat extends UsageTotals {
  model: string
  share: number
}

export interface UsageIp {
  ip: string
  firstSeen: string | null
  lastSeen: string | null
}

/** GET /api/keys/{id}/usage */
export interface KeyUsageResponse {
  key: KeyView
  days: number
  from: string
  to: string
  totals: UsageTotals
  lifetime: UsageTotals
  daily: UsageDailyPoint[]
  ips: UsageIp[]
  topModels: UsageModelStat[]
}

export interface LatencyStats {
  count: number
  p50: number | null
  p95: number | null
  max: number | null
}

export interface StatsWindow {
  requests: number
  tokensIn: number
  tokensOut: number
  tokens: number
  credits: number
  logRequests: number
  errors: number
  errorRate: number
  firstTokenMs: LatencyStats
}

export interface StatsOverviewResponse {
  today: StatsWindow
  last7Days: StatsWindow
  generatedAt: string
}

export interface StatsDailyPoint {
  day: string
  requests: number
  tokensIn: number
  tokensOut: number
  tokens: number
  credits: number
}

export interface StatsDailyResponse {
  days: StatsDailyPoint[]
  from: string
  to: string
}

export interface StatsHourlyPoint {
  hour: string
  requests: number
  tokensIn: number
  tokensOut: number
  tokens: number
  credits: number
}

export interface StatsHourlyResponse {
  hours: StatsHourlyPoint[]
  from: string
  to: string
}

export interface ModelStatRow {
  model: string
  requests: number
  tokensIn: number
  tokensOut: number
  tokens: number
  credits: number
  share: number
}

export interface StatsModelsResponse {
  models: ModelStatRow[]
  generatedAt: string
}

export interface KeyStatRow {
  keyId: string | null
  name: string | null
  prefix: string | null
  requests: number
  tokensIn: number
  tokensOut: number
  tokens: number
  credits: number
  tokenQuota: number | null
  tokensUsed: number
  remainingQuota: number | null
}

export interface StatsKeysResponse {
  keys: KeyStatRow[]
  generatedAt: string
}

export type GatewayProtocol = 'chat' | 'responses' | 'messages'

/** 请求日志：只有元数据，永不含正文/凭据。 */
export interface RequestLogEntry {
  id: number
  ts: string
  keyId: string | null
  keyName: string | null
  keyPrefix: string | null
  accountId: string | null
  protocol: GatewayProtocol | string
  model: string
  statusCode: number | null
  firstTokenMs: number | null
  totalMs: number | null
  promptTokens: number | null
  completionTokens: number | null
  credit: number | null
  cacheHit: boolean | null
  clientIp: string | null
  errorCode: string | null
}

/** GET /api/logs（keyset 分页：nextCursor 为上一页最后一条 id）。 */
export interface LogsResponse {
  logs: RequestLogEntry[]
  nextCursor: string | null
}

export interface GatewaySettings {
  modelAliases: Record<string, string>
  logRetentionDays: number
  limits?: {
    maxAliases: number
    logRetentionDays: { min: number; max: number }
  }
}

export type GatewaySettingsPatch = {
  modelAliases?: Record<string, string>
  logRetentionDays?: number
}

/* ── 模型中心与测试台（契约 §4）────────────────────────── */

/** 模型目录条目；`multiplier` 上游不给时恒为 null，不编造。 */
export interface ModelItem {
  id: string
  displayName: string
  contextWindow: number | null
  maxOutput: number | null
  multiplier: number | null
  capabilities: string[]
  /** upstream | cache | static | alias（alias 仅 mock 用来说明别名条目）。 */
  source: string
  observedCreditsPerRequest?: number | null
}

export interface ModelsResponse {
  models: ModelItem[]
  fetchedAt: string
  source: string
}

export interface ChatMessage {
  role: 'system' | 'user' | 'assistant'
  content: string
}

/** POST /api/playground/chat：与 /v1/chat/completions 同 body。 */
export interface PlaygroundChatRequest {
  model: string
  messages: ChatMessage[]
  stream: boolean
  temperature?: number
  max_tokens?: number
}

/** SSE 帧里可能出现的 usage（OpenAI 命名 + 腾讯的 credit）。 */
export interface ChatUsage {
  promptTokens: number
  completionTokens: number
  totalTokens: number
  credit?: number | null
}

/** 协议原生错误体（/v1 与 playground 共用）。 */
export interface NativeErrorBody {
  error: { message: string; type?: string | null; code?: string | null; param?: unknown }
}

/* ── 本机 Token 统计（契约 §4.5）────────────────────────── */

export interface TokenCounts {
  total: number
  input: number
  output: number
  cacheRead: number
  cacheWrite: number
  uncachedInput: number
  records: number
  /** 0..1；input 为 0 时后端给 null。 */
  cacheHitRate: number | null
}

export interface TokenSourceRow extends TokenCounts {
  key: string
  kind?: string
  files: number
  parseErrors: number
  supported: boolean
  reason: string
}

export interface TokenTopRow extends TokenCounts {
  key: string
}

export interface TokenProjectRow extends TokenCounts {
  name: string
  sessions: number
}

export interface TokenScanInfo {
  files: number
  parseErrors: number
}

/** GET /api/token-stats/overview */
export interface TokenOverviewResponse {
  generatedAt: string
  rangeDays: number
  from: string
  to: string
  totals: TokenCounts
  sources: TokenSourceRow[]
  models: TokenTopRow[]
  projects: TokenTopRow[]
  scan: TokenScanInfo
}

export interface TokenDailyRow extends TokenCounts {
  date: string
  bySource: Record<string, TokenCounts>
  byModel: Record<string, TokenCounts>
}

/** GET /api/token-stats/daily */
export interface TokenDailyResponse {
  generatedAt: string
  rangeDays: number
  from: string
  to: string
  days: TokenDailyRow[]
}

export interface TokenSessionRow extends TokenCounts {
  sessionId: string
  source: string
  project: string
  lastUsedAt: string | null
  lastTs: number | null
}

/** GET /api/token-stats/sessions */
export interface TokenSessionsResponse {
  generatedAt: string
  total: number
  sessions: TokenSessionRow[]
}

/** GET /api/token-stats/projects */
export interface TokenProjectsResponse {
  generatedAt: string
  total: number
  projects: TokenProjectRow[]
}

export interface TokenSourceStatus {
  key: string
  kind?: string
  supported: boolean
  reason: string
  files: number
  records: number
}

export interface TokenScanReport {
  startedAt: string
  durationMs: number
  files: number
  changed: number
  unchanged: number
  removed: number
  duplicates: number
  deduped: number
  parseErrors: number
  cacheBytes: number
  cacheRebuilt: boolean
}

/** GET /api/token-stats/status */
export interface TokenStatsStatus {
  ready: boolean
  loaded?: boolean
  scanning: boolean
  cacheRebuilt?: boolean
  cache: {
    file?: string
    exists: boolean
    sizeBytes: number
    ageSec: number | null
    version?: number
  }
  lastScan: TokenScanReport | null
  lastError?: string | null
  sources: TokenSourceStatus[]
  totals?: TokenCounts
  files?: number
  generatedAt?: string | null
  checkedAt?: string
}

/* ── 会话关联（M2）──────────────────────────────────── */

export type LinkClient = 'workbuddy' | 'ide' | 'vscode'

export interface SessionLinkCopy {
  accountId: string
  sessionId: string
  baselineHash: string | null
  status: string
  updatedAt: string
}

export interface SessionLink {
  id: string
  client: string
  sourceAccountId: string
  sourceSessionId: string
  title: string
  baselineHash: string | null
  createdAt: string
  updatedAt: string
  copies: SessionLinkCopy[]
}

export interface SessionLinksResponse {
  links: SessionLink[]
}

export interface LinkSyncRequest {
  overwrite: boolean
  targetAccountId?: string
}

export interface LinkSyncCopyResult {
  accountId: string
  sessionId: string
  status: string
  appended: number
  overwritten: boolean
  conflict: Record<string, unknown> | null
  newBaselineHash: string | null
  targetAhead?: boolean
  error?: { code?: string; message?: string } | null
}

export interface LinkSyncResponse {
  linkId: string
  ok: boolean
  failed: number
  results: LinkSyncCopyResult[]
}

/* ── 自动轮换 ───────────────────────────────────────── */

export interface RotateStatus {
  enabled: boolean
  strategy: string
  lastRunAt: string | null
  lastResult: Record<string, unknown> | null
  nextRunAt: string | null
}

/* ── 模型限额（网关台账）────────────────────────────── */

/** 单个受限模型；`resetAt` 为 epoch 毫秒（兼容秒级输入）。 */
export interface RateLimitEntry {
  model: string | null
  resetAt: number
  firstSeenAt?: number | null
  hitCount?: number | null
}

export interface RateLimitAccount {
  accountId: string
  limited: RateLimitEntry[]
}

/* ── 开机自启（系统注册表）────────────────────────────── */

/**
 * GET/PUT /api/system/autostart
 *
 * 只做当前用户级的登录自启（HKCU Run），不需要管理员权限，也不改动数据目录。
 * 非 Windows 平台 `supported=false`，此时 `enabled` 恒为 false。
 */
export interface AutostartStatus {
  supported: boolean
  enabled: boolean
  /** 平台不支持或注册失败时的说明；正常为空。 */
  detail?: string
}

export interface AutostartPatch {
  enabled: boolean
}

/** GET /api/rate-limits —— 本机网关日志聚合出的模型限额。 */
export interface RateLimitsResponse {
  /** ISO 8601 时间戳（后端契约）。 */
  scannedAt: string
  source: string
  accounts: RateLimitAccount[]
}
