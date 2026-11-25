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
}

/** GET /api/settings —— 顶层对象，不再包一层 settings。 */
export interface Settings {
  scheduler: SchedulerSettings
  credits: CreditsSettings
}

/** PUT /api/settings 允许只传要改的段/字段。 */
export type SettingsPatch = {
  scheduler?: Partial<Record<ScheduleKind, Partial<ScheduleTimes>>>
  credits?: Partial<CreditsSettings>
}

/** 任务日志类型；travel 来自 DB schema 的 checkin_logs.kind。 */
export type CheckinKind = 'checkin' | 'travel' | 'active' | 'keepalive'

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
