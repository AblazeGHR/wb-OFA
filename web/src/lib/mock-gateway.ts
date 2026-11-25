/**
 * 网关管理面的 mock（密钥 / 日志 / 统计 / 网关设置）。
 *
 * 与 `mock.ts` 分开只是为了控制单文件体量：这里不依赖主 mock 的运行时状态，
 * 由 `mock.ts` 在 `createState()` 里构造一份，并在路由未命中时委派过来。
 * 明文只在创建/轮换的响应里出现一次，与真实后端一致。
 */
import type {
  GatewaySettings,
  KeyView,
  ModelItem,
  ModelsResponse,
  RequestLogEntry,
  StatsDailyPoint,
  StatsWindow,
} from './types'

export interface MockKeyRecord extends KeyView {
  /** 内部保存的明文，只在 create/rotate 响应里出现。 */
  secret: string
}

export interface GatewayMockState {
  keys: MockKeyRecord[]
  models: ModelItem[]
  modelsProbeFails: boolean
  logs: RequestLogEntry[]
  usage: StatsDailyPoint[]
  settings: GatewaySettings
  seq: number
}

export interface GatewayMockOptions {
  keys?: KeyView[]
  /** 覆盖模型目录；默认含 alias 条目与 multiplier=null。 */
  models?: ModelItem[]
  /** 模拟上游目录探测失败：refresh=true 时回退静态清单（source=static）。 */
  modelsProbeFails?: boolean
  logs?: RequestLogEntry[]
  usage?: StatsDailyPoint[]
  settings?: GatewaySettings
}

export interface GatewayMockResult {
  status: number
  body: unknown
}

export interface GatewayMockRequest {
  method: string
  path: string
  body?: unknown
}

const NAME_MAX = 64
const MAX_IPS_MAX = 1000
const TOKEN_QUOTA_MAX = 1_000_000_000
const KEYS_LIMIT_MAX = 200
const LOGS_LIMIT_MAX = 200
const DAILY_DAYS_MAX = 90
const HOURLY_HOURS_MAX = 168
const MAX_ALIASES = 100
const RETENTION_MIN = 1
const RETENTION_MAX = 365
const SECRET_FIELDS = new Set(['secret', 'key', 'key_hash', 'keyHash', 'hash'])
const DISPLAY_FIELDS = new Set([
  'id',
  'prefix',
  'tokensUsed',
  'ipCount',
  'remainingQuota',
  'createdAt',
  'lastUsedAt',
])

const MODELS = ['hunyuan-large', 'gpt-4o', 'claude-sonnet-4', 'deepseek-chat']
const PROTOCOLS = ['chat', 'responses', 'messages']
const IPS = ['127.0.0.1', '192.168.1.20', '10.0.0.5']

function iso(offsetMs: number): string {
  return new Date(Date.now() + offsetMs).toISOString()
}

function dayKey(offsetDays: number): string {
  const moment = new Date()
  moment.setDate(moment.getDate() + offsetDays)
  return moment.toISOString().slice(0, 10)
}

function errorBody(code: string, message: string, details?: Record<string, unknown>) {
  return { error: { code, message, details: details ?? {} } }
}

function invalid(field: string, message: string, value?: unknown): GatewayMockResult {
  const details: Record<string, unknown> = { field, message }
  if (value !== undefined) details.value = String(value).slice(0, 64)
  return { status: 422, body: errorBody('invalid_request', `${field} 非法：${message}`, details) }
}

const DEFAULT_MODELS: ModelItem[] = [
  {
    id: 'hunyuan-large',
    displayName: '混元 Large',
    contextWindow: 131_072,
    maxOutput: 8_192,
    multiplier: null,
    capabilities: ['chat', 'stream'],
    source: 'upstream',
    observedCreditsPerRequest: 4.2,
  },
  {
    id: 'gpt-4o',
    displayName: 'gpt-4o → hunyuan-large（别名）',
    contextWindow: null,
    maxOutput: null,
    multiplier: null,
    capabilities: ['chat', 'stream'],
    source: 'alias',
    observedCreditsPerRequest: null,
  },
  {
    id: 'claude-sonnet-4',
    displayName: 'Claude Sonnet 4',
    contextWindow: 200_000,
    maxOutput: 8_192,
    multiplier: null,
    capabilities: ['chat', 'stream'],
    source: 'upstream',
    observedCreditsPerRequest: null,
  },
  {
    id: 'deepseek-chat',
    displayName: 'DeepSeek Chat',
    contextWindow: 65_536,
    maxOutput: 4_096,
    multiplier: null,
    capabilities: ['chat'],
    source: 'static',
    observedCreditsPerRequest: 1.5,
  },
]

function defaultKeys(): MockKeyRecord[] {
  return [
    {
      id: 'key_mock_01',
      name: '本地开发',
      prefix: 'sk-ofa-1',
      secret: 'sk-ofa-mock-secret-01',
      variantLimit: null,
      expiresAt: iso(30 * 86_400_000),
      maxIps: 10,
      ipAllowlist: ['127.0.0.1'],
      modelAllowlist: [],
      tokenQuota: 100_000,
      tokensUsed: 24_000,
      remainingQuota: 76_000,
      disabled: false,
      ipCount: 2,
      createdAt: iso(-10 * 86_400_000),
      lastUsedAt: iso(-2 * 3_600_000),
    },
    {
      id: 'key_mock_02',
      name: '自动化测试',
      prefix: 'sk-ofa-2',
      secret: 'sk-ofa-mock-secret-02',
      variantLimit: 'cn',
      expiresAt: null,
      maxIps: null,
      ipAllowlist: [],
      modelAllowlist: ['hunyuan-large'],
      tokenQuota: null,
      tokensUsed: 1_200,
      remainingQuota: null,
      disabled: true,
      ipCount: 1,
      createdAt: iso(-6 * 86_400_000),
      lastUsedAt: iso(-3 * 86_400_000),
    },
    {
      id: 'key_mock_03',
      name: '已过期的旧 key',
      prefix: 'sk-ofa-3',
      secret: 'sk-ofa-mock-secret-03',
      variantLimit: 'ai',
      expiresAt: iso(-86_400_000),
      maxIps: 5,
      ipAllowlist: [],
      modelAllowlist: [],
      tokenQuota: 5_000,
      tokensUsed: 5_000,
      remainingQuota: 0,
      disabled: false,
      ipCount: 0,
      createdAt: iso(-40 * 86_400_000),
      lastUsedAt: null,
    },
  ]
}

function defaultLogs(): RequestLogEntry[] {
  const statuses: Array<{ code: number; error: string | null }> = [
    { code: 200, error: null },
    { code: 200, error: null },
    { code: 200, error: null },
    { code: 200, error: null },
    { code: 429, error: 'quota_exceeded' },
    { code: 403, error: 'key_disabled' },
    { code: 401, error: 'invalid_key' },
    { code: 502, error: 'upstream_error' },
  ]
  const rows: RequestLogEntry[] = []
  for (let index = 0; index < 60; index += 1) {
    const status = statuses[index % statuses.length]
    const keyIndex = index % 3
    const prompt = 300 + index * 17
    const completion = 120 + index * 11
    rows.push({
      id: 60 - index,
      ts: iso(-(index + 1) * 29 * 60_000),
      keyId: keyIndex === 2 ? null : `key_mock_0${keyIndex + 1}`,
      keyName: keyIndex === 2 ? null : keyIndex === 0 ? '本地开发' : '自动化测试',
      keyPrefix: keyIndex === 2 ? null : `sk-ofa-${keyIndex + 1}`,
      accountId: index % 4 === 0 ? null : 'acc_mock_cn_01',
      protocol: PROTOCOLS[index % PROTOCOLS.length],
      model: MODELS[index % MODELS.length],
      statusCode: status.code,
      firstTokenMs: status.code === 200 ? 400 + index * 9 : null,
      totalMs: status.code === 200 ? 900 + index * 13 : 120 + index,
      promptTokens: status.code === 200 ? prompt : null,
      completionTokens: status.code === 200 ? completion : null,
      credit: status.code === 200 ? Math.max(1, Math.round((prompt + completion) / 100)) : null,
      cacheHit: index % 9 === 0,
      clientIp: IPS[index % IPS.length],
      errorCode: status.error,
    })
  }
  return rows
}

function defaultUsage(): StatsDailyPoint[] {
  return Array.from({ length: 30 }, (_, index) => {
    const day = dayKey(index - 29)
    const factor = index < 8 ? 0 : index - 5
    const requests = factor * 3
    const tokensIn = factor * 240
    const tokensOut = factor * 160
    return {
      day,
      requests,
      tokensIn,
      tokensOut,
      tokens: tokensIn + tokensOut,
      credits: Math.round((tokensIn + tokensOut) / 100),
    }
  })
}

export function createGatewayMockState(options: GatewayMockOptions = {}): GatewayMockState {
  const keys = (options.keys ?? defaultKeys()).map((key) => ({
    ...structuredClone(key),
    secret: `sk-ofa-mock-${key.id}`,
  }))
  return {
    keys,
    models: structuredClone(options.models ?? DEFAULT_MODELS),
    modelsProbeFails: options.modelsProbeFails ?? false,
    logs: structuredClone(options.logs ?? defaultLogs()),
    usage: structuredClone(options.usage ?? defaultUsage()),
    settings: structuredClone(
      options.settings ?? {
        modelAliases: { 'gpt-4o': 'hunyuan-large' },
        logRetentionDays: 90,
        limits: { maxAliases: MAX_ALIASES, logRetentionDays: { min: RETENTION_MIN, max: RETENTION_MAX } },
      },
    ),
    seq: 10,
  }
}

/* ── 校验 ─────────────────────────────────────────────── */

function asString(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

function cleanName(raw: unknown): string | GatewayMockResult {
  const text = asString(raw)?.trim() ?? ''
  if (!text) return invalid('name', `必填，1..${NAME_MAX} 个字符`)
  if (text.length > NAME_MAX) return invalid('name', `最长 ${NAME_MAX} 个字符`, text.length)
  return text
}

function cleanVariant(raw: unknown): string | null | GatewayMockResult {
  if (raw === null || raw === undefined) return null
  const text = asString(raw)?.trim().toLowerCase()
  if (text === 'cn' || text === 'ai') return text
  return invalid('variantLimit', "只能是 'cn' / 'ai' / null", raw)
}

function cleanExpires(raw: unknown): string | null | GatewayMockResult {
  if (raw === null || raw === undefined) return null
  const text = asString(raw)?.trim() ?? ''
  if (!text) return invalid('expiresAt', '必须是 ISO 8601 字符串或 null')
  const moment = Date.parse(text)
  if (Number.isNaN(moment)) return invalid('expiresAt', '无法解析为 ISO 8601', text)
  if (moment <= Date.now()) return invalid('expiresAt', '必须是未来时刻', text)
  return new Date(moment).toISOString()
}

function cleanOptionalInt(
  raw: unknown,
  field: string,
  minimum: number,
  maximum: number,
): number | null | GatewayMockResult {
  if (raw === null || raw === undefined) return null
  if (typeof raw !== 'number' || !Number.isInteger(raw)) return invalid(field, '必须是整数或 null', raw)
  if (raw < minimum || raw > maximum) return invalid(field, `必须在 ${minimum}..${maximum} 之间`, raw)
  return raw
}

const IPV4 = /^(\d{1,3}\.){3}\d{1,3}(\/\d{1,2})?$/

function cleanIpList(raw: unknown): string[] | GatewayMockResult {
  if (raw === null || raw === undefined) return []
  if (!Array.isArray(raw)) return invalid('ipAllowlist', '必须是数组')
  if (raw.length > 100) return invalid('ipAllowlist', '最多 100 项', raw.length)
  const cleaned: string[] = []
  for (const entry of raw) {
    if (typeof entry !== 'string' || !entry.trim()) {
      return invalid('ipAllowlist', '每项必须是非空字符串', entry)
    }
    const text = entry.trim()
    if (!IPV4.test(text) && !text.includes(':')) {
      return invalid('ipAllowlist', '不是合法的 IP 或 CIDR 网段', text)
    }
    if (!cleaned.includes(text)) cleaned.push(text)
  }
  return cleaned
}

function cleanModelList(raw: unknown): string[] | GatewayMockResult {
  if (raw === null || raw === undefined) return []
  if (!Array.isArray(raw)) return invalid('modelAllowlist', '必须是数组')
  if (raw.length > 200) return invalid('modelAllowlist', '最多 200 项', raw.length)
  const cleaned: string[] = []
  for (const entry of raw) {
    if (typeof entry !== 'string' || !entry.trim()) {
      return invalid('modelAllowlist', '每项必须是非空字符串', entry)
    }
    const text = entry.trim()
    if (!cleaned.includes(text)) cleaned.push(text)
  }
  return cleaned
}

function isResult(value: unknown): value is GatewayMockResult {
  return typeof value === 'object' && value !== null && 'status' in value && 'body' in value
}

/* ── 视图与聚合 ───────────────────────────────────────── */

function keyView(key: MockKeyRecord): KeyView {
  const { secret: _secret, ...view } = key
  return view
}

function findKey(state: GatewayMockState, id: string): MockKeyRecord | undefined {
  return state.keys.find((key) => key.id === id)
}

function logsFor(state: GatewayMockState, keyId: string): RequestLogEntry[] {
  return state.logs.filter((log) => log.keyId === keyId)
}

function totalsOf(points: StatsDailyPoint[]) {
  return points.reduce(
    (acc, point) => ({
      requests: acc.requests + point.requests,
      tokensIn: acc.tokensIn + point.tokensIn,
      tokensOut: acc.tokensOut + point.tokensOut,
      credits: acc.credits + point.credits,
    }),
    { requests: 0, tokensIn: 0, tokensOut: 0, credits: 0 },
  )
}

function keyDaily(state: GatewayMockState, key: MockKeyRecord, days: number): StatsDailyPoint[] {
  const weight = key.tokenQuota ? Math.max(1, Math.round(key.tokensUsed / 2000)) : 1
  return state.usage.slice(-days).map((point) => ({
    day: point.day,
    requests: Math.round(point.requests / 10) * weight,
    tokensIn: Math.round(point.tokensIn / 10) * weight,
    tokensOut: Math.round(point.tokensOut / 10) * weight,
    tokens: Math.round(point.tokens / 10) * weight,
    credits: Math.round(point.credits / 10) * weight,
  }))
}

function percentile(values: number[], ratio: number): number | null {
  if (values.length === 0) return null
  const sorted = [...values].sort((left, right) => left - right)
  return sorted[Math.min(sorted.length - 1, Math.round(ratio * (sorted.length - 1)))]
}

function windowOf(requests: RequestLogEntry[], usage: StatsDailyPoint[]): StatsWindow {
  const totals = totalsOf(usage)
  const errors = requests.filter((log) => (log.statusCode ?? 0) >= 400).length
  const latencies = requests
    .map((log) => log.firstTokenMs)
    .filter((value): value is number => typeof value === 'number')
  return {
    requests: totals.requests,
    tokensIn: totals.tokensIn,
    tokensOut: totals.tokensOut,
    tokens: totals.tokensIn + totals.tokensOut,
    credits: totals.credits,
    logRequests: requests.length,
    errors,
    errorRate: requests.length > 0 ? Number((errors / requests.length).toFixed(4)) : 0,
    firstTokenMs: {
      count: latencies.length,
      p50: percentile(latencies, 0.5),
      p95: percentile(latencies, 0.95),
      max: latencies.length > 0 ? Math.max(...latencies) : null,
    },
  }
}

/* ── 路由 ─────────────────────────────────────────────── */

function handleKeys(state: GatewayMockState, path: string, method: string, url: URL, body: unknown): GatewayMockResult | null {
  if (path === '/api/keys' && method === 'GET') {
    const limit = Math.min(Math.max(Number(url.searchParams.get('limit') ?? 50) || 50, 1), KEYS_LIMIT_MAX)
    return {
      status: 200,
      body: { keys: state.keys.slice(0, limit).map(keyView), snapshotAt: iso(0) },
    }
  }

  if (path === '/api/keys' && method === 'POST') {
    const payload = (body ?? {}) as Record<string, unknown>
    const name = cleanName(payload.name)
    if (isResult(name)) return name
    const variant = cleanVariant(payload.variantLimit)
    if (isResult(variant)) return variant
    const expiresAt = cleanExpires(payload.expiresAt)
    if (isResult(expiresAt)) return expiresAt
    const maxIps = cleanOptionalInt(payload.maxIps, 'maxIps', 1, MAX_IPS_MAX)
    if (isResult(maxIps)) return maxIps
    const quota = cleanOptionalInt(payload.tokenQuota, 'tokenQuota', 1, TOKEN_QUOTA_MAX)
    if (isResult(quota)) return quota
    const ipList = cleanIpList(payload.ipAllowlist)
    if (isResult(ipList)) return ipList
    const modelList = cleanModelList(payload.modelAllowlist)
    if (isResult(modelList)) return modelList

    state.seq += 1
    const secret = `sk-ofa-${String(state.seq).padStart(8, '0')}${'0'.repeat(32)}`
    const key: MockKeyRecord = {
      id: `key_mock_${String(state.seq).padStart(2, '0')}`,
      name,
      prefix: secret.slice(0, 8),
      secret,
      variantLimit: variant as KeyView['variantLimit'],
      expiresAt,
      maxIps,
      ipAllowlist: ipList,
      modelAllowlist: modelList,
      tokenQuota: quota,
      tokensUsed: 0,
      remainingQuota: quota,
      disabled: false,
      ipCount: 0,
      createdAt: iso(0),
      lastUsedAt: null,
    }
    state.keys.unshift(key)
    return { status: 201, body: { key: keyView(key), secret } }
  }

  const usageMatch = /^\/api\/keys\/([^/]+)\/usage$/.exec(path)
  if (usageMatch && method === 'GET') {
    const key = findKey(state, decodeURIComponent(usageMatch[1]))
    if (!key) return { status: 404, body: errorBody('key_not_found', '密钥不存在') }
    const days = Math.min(Math.max(Number(url.searchParams.get('days') ?? 30) || 30, 1), DAILY_DAYS_MAX)
    const daily = keyDaily(state, key, days)
    const totals = { ...totalsOf(daily), tokens: totalsOf(daily).tokensIn + totalsOf(daily).tokensOut }
    const lifetime = { ...totalsOf(state.usage), tokens: totalsOf(state.usage).tokensIn + totalsOf(state.usage).tokensOut }
    const keyLogs = logsFor(state, key.id)
    const byModel = new Map<string, number>()
    for (const log of keyLogs) byModel.set(log.model, (byModel.get(log.model) ?? 0) + 1)
    const totalModelRequests = Math.max([...byModel.values()].reduce((a, b) => a + b, 0), 1)
    return {
      status: 200,
      body: {
        key: keyView(key),
        days,
        from: daily[0]?.day ?? dayKey(-days + 1),
        to: daily[daily.length - 1]?.day ?? dayKey(0),
        totals,
        lifetime,
        daily,
        ips: [...new Set(keyLogs.map((log) => log.clientIp).filter((ip): ip is string => Boolean(ip)))].map(
          (ip) => ({ ip, firstSeen: iso(-5 * 86_400_000), lastSeen: iso(-3_600_000) }),
        ),
        topModels: [...byModel.entries()]
          .sort((left, right) => right[1] - left[1])
          .slice(0, 10)
          .map(([model, requests]) => ({
            model,
            requests,
            tokensIn: requests * 240,
            tokensOut: requests * 160,
            tokens: requests * 400,
            credits: requests * 4,
            share: Number((requests / totalModelRequests).toFixed(4)),
          })),
      },
    }
  }

  const rotateMatch = /^\/api\/keys\/([^/]+)\/rotate$/.exec(path)
  if (rotateMatch && method === 'POST') {
    const key = findKey(state, decodeURIComponent(rotateMatch[1]))
    if (!key) return { status: 404, body: errorBody('key_not_found', '密钥不存在') }
    state.seq += 1
    const secret = `sk-ofa-${String(state.seq).padStart(8, '0')}${'1'.repeat(32)}`
    key.secret = secret
    key.prefix = secret.slice(0, 8)
    return { status: 200, body: { key: keyView(key), secret } }
  }

  const keyMatch = /^\/api\/keys\/([^/]+)$/.exec(path)
  if (keyMatch) {
    const key = findKey(state, decodeURIComponent(keyMatch[1]))
    if (!key) return { status: 404, body: errorBody('key_not_found', '密钥不存在') }

    if (method === 'GET') return { status: 200, body: keyView(key) }

    if (method === 'DELETE') {
      state.keys = state.keys.filter((item) => item.id !== key.id)
      return { status: 200, body: { deleted: true, id: key.id } }
    }

    if (method === 'PATCH') {
      const payload = (body ?? {}) as Record<string, unknown>
      for (const field of Object.keys(payload)) {
        if (SECRET_FIELDS.has(field)) {
          return {
            status: 422,
            body: errorBody('invalid_request', `不接受密钥材料字段：${field}`, {
              field,
              message: '换新明文请用 POST /api/keys/{id}/rotate',
            }),
          }
        }
        if (DISPLAY_FIELDS.has(field)) continue
        if (
          !['name', 'expiresAt', 'maxIps', 'ipAllowlist', 'modelAllowlist', 'tokenQuota', 'variantLimit', 'disabled'].includes(
            field,
          )
        ) {
          return invalid(field, '不可写字段')
        }
      }
      const changed: string[] = []
      if ('name' in payload) {
        const name = cleanName(payload.name)
        if (isResult(name)) return name
        key.name = name
        changed.push('name')
      }
      if ('variantLimit' in payload) {
        const variant = cleanVariant(payload.variantLimit)
        if (isResult(variant)) return variant
        key.variantLimit = variant as KeyView['variantLimit']
        changed.push('variantLimit')
      }
      if ('expiresAt' in payload) {
        const expires = cleanExpires(payload.expiresAt)
        if (isResult(expires)) return expires
        key.expiresAt = expires
        changed.push('expiresAt')
      }
      if ('maxIps' in payload) {
        const maxIps = cleanOptionalInt(payload.maxIps, 'maxIps', 1, MAX_IPS_MAX)
        if (isResult(maxIps)) return maxIps
        key.maxIps = maxIps
        changed.push('maxIps')
      }
      if ('tokenQuota' in payload) {
        const quota = cleanOptionalInt(payload.tokenQuota, 'tokenQuota', 1, TOKEN_QUOTA_MAX)
        if (isResult(quota)) return quota
        key.tokenQuota = quota
        key.remainingQuota = quota === null ? null : Math.max(0, quota - key.tokensUsed)
        changed.push('tokenQuota')
      }
      if ('ipAllowlist' in payload) {
        const list = cleanIpList(payload.ipAllowlist)
        if (isResult(list)) return list
        key.ipAllowlist = list
        changed.push('ipAllowlist')
      }
      if ('modelAllowlist' in payload) {
        const list = cleanModelList(payload.modelAllowlist)
        if (isResult(list)) return list
        key.modelAllowlist = list
        changed.push('modelAllowlist')
      }
      if ('disabled' in payload) {
        if (typeof payload.disabled !== 'boolean') return invalid('disabled', '必须是布尔值 true/false')
        key.disabled = payload.disabled
        changed.push('disabled')
      }
      if (changed.length === 0) {
        return {
          status: 422,
          body: errorBody('invalid_request', 'PATCH 至少要包含一个可写字段', {
            fields: ['name', 'expiresAt', 'maxIps', 'tokenQuota', 'variantLimit', 'disabled'],
          }),
        }
      }
      return { status: 200, body: keyView(key) }
    }
  }

  return null
}

function handleLogs(state: GatewayMockState, url: URL): GatewayMockResult {
  const limit = Math.min(
    Math.max(Number(url.searchParams.get('limit') ?? 50) || 50, 1),
    LOGS_LIMIT_MAX,
  )
  const cursor = url.searchParams.get('cursor') ?? ''
  const keyId = url.searchParams.get('keyId') ?? ''
  const model = url.searchParams.get('model') ?? ''
  const status = url.searchParams.get('status') ?? ''
  const protocol = url.searchParams.get('protocol') ?? ''

  let logs = [...state.logs].sort((left, right) => right.id - left.id)
  if (cursor) {
    const before = Number(cursor)
    if (!Number.isFinite(before)) {
      return invalid('cursor', '分页游标非法', cursor)
    }
    logs = logs.filter((log) => log.id < before)
  }
  if (keyId) logs = logs.filter((log) => log.keyId === keyId)
  if (model) logs = logs.filter((log) => log.model === model)
  if (protocol) {
    if (!PROTOCOLS.includes(protocol)) {
      return invalid('protocol', "只接受 'chat'/'responses'/'messages'", protocol)
    }
    logs = logs.filter((log) => log.protocol === protocol)
  }
  if (status) {
    const text = status.trim().toLowerCase()
    if (/^\d{3}$/.test(text)) {
      logs = logs.filter((log) => log.statusCode === Number(text))
    } else if (/^[1-5]xx$/.test(text)) {
      const base = Number(text[0]) * 100
      logs = logs.filter(
        (log) => (log.statusCode ?? 0) >= base && (log.statusCode ?? 0) <= base + 99,
      )
    } else {
      return invalid('status', "只接受三位状态码或 '2xx'/'4xx'/'5xx'", status)
    }
  }

  const page = logs.slice(0, limit)
  return {
    status: 200,
    body: {
      logs: structuredClone(page),
      nextCursor: logs.length >= limit && page.length > 0 ? String(page[page.length - 1].id) : null,
    },
  }
}

function handleStats(state: GatewayMockState, path: string, url: URL): GatewayMockResult {
  const now = new Date()
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const weekStart = todayStart - 6 * 86_400_000

  if (path === '/api/stats/overview') {
    const todayLogs = state.logs.filter((log) => Date.parse(log.ts) >= todayStart)
    const weekLogs = state.logs.filter((log) => Date.parse(log.ts) >= weekStart)
    return {
      status: 200,
      body: {
        today: windowOf(todayLogs, state.usage.slice(-1)),
        last7Days: windowOf(weekLogs, state.usage.slice(-7)),
        generatedAt: iso(0),
      },
    }
  }

  if (path === '/api/stats/daily') {
    const days = Math.min(
      Math.max(Number(url.searchParams.get('days') ?? 14) || 14, 1),
      DAILY_DAYS_MAX,
    )
    const points = state.usage.slice(-days)
    return {
      status: 200,
      body: {
        days: structuredClone(points),
        from: points[0]?.day ?? dayKey(-days + 1),
        to: points[points.length - 1]?.day ?? dayKey(0),
      },
    }
  }

  if (path === '/api/stats/hourly') {
    const hours = Math.min(
      Math.max(Number(url.searchParams.get('hours') ?? 24) || 24, 1),
      HOURLY_HOURS_MAX,
    )
    const points = Array.from({ length: hours }, (_, index) => {
      const moment = new Date(now.getTime() - (hours - 1 - index) * 3_600_000)
      const factor = index % 6
      return {
        hour: moment.toISOString().slice(0, 13),
        requests: factor * 2,
        tokensIn: factor * 200,
        tokensOut: factor * 140,
        tokens: factor * 340,
        credits: factor,
      }
    })
    return {
      status: 200,
      body: { hours: points, from: points[0].hour, to: points[points.length - 1].hour },
    }
  }

  if (path === '/api/stats/models') {
    const byModel = new Map<string, RequestLogEntry[]>()
    for (const log of state.logs) {
      const list = byModel.get(log.model) ?? []
      list.push(log)
      byModel.set(log.model, list)
    }
    const total = Math.max(state.logs.length, 1)
    const models = [...byModel.entries()]
      .map(([model, logs]) => {
        const prompt = logs.reduce((acc, log) => acc + (log.promptTokens ?? 0), 0)
        const completion = logs.reduce((acc, log) => acc + (log.completionTokens ?? 0), 0)
        return {
          model,
          requests: logs.length,
          tokensIn: prompt,
          tokensOut: completion,
          tokens: prompt + completion,
          credits: logs.reduce((acc, log) => acc + (log.credit ?? 0), 0),
          share: Number((logs.length / total).toFixed(4)),
        }
      })
      .sort((left, right) => right.requests - left.requests)
    return { status: 200, body: { models, generatedAt: iso(0) } }
  }

  if (path === '/api/stats/keys') {
    const byKey = new Map<string, RequestLogEntry[]>()
    for (const log of state.logs) {
      const id = log.keyId ?? ''
      const list = byKey.get(id) ?? []
      list.push(log)
      byKey.set(id, list)
    }
    const keys = [...byKey.entries()]
      .map(([keyId, logs]) => {
        const known = keyId ? findKey(state, keyId) : undefined
        const prompt = logs.reduce((acc, log) => acc + (log.promptTokens ?? 0), 0)
        const completion = logs.reduce((acc, log) => acc + (log.completionTokens ?? 0), 0)
        return {
          keyId: keyId || null,
          name: known?.name ?? null,
          prefix: known?.prefix ?? null,
          requests: logs.length,
          tokensIn: prompt,
          tokensOut: completion,
          tokens: prompt + completion,
          credits: logs.reduce((acc, log) => acc + (log.credit ?? 0), 0),
          tokenQuota: known?.tokenQuota ?? null,
          tokensUsed: known?.tokensUsed ?? 0,
          remainingQuota: known?.remainingQuota ?? null,
        }
      })
      .sort((left, right) => right.requests - left.requests)
    return { status: 200, body: { keys, generatedAt: iso(0) } }
  }

  return { status: 404, body: errorBody('not_found', '未知统计路径') }
}

function handleGatewaySettings(
  state: GatewayMockState,
  method: string,
  body: unknown,
): GatewayMockResult {
  if (method === 'GET') return { status: 200, body: structuredClone(state.settings) }

  const payload = (body ?? {}) as Record<string, unknown>
  for (const field of Object.keys(payload)) {
    if (field !== 'modelAliases' && field !== 'logRetentionDays') {
      return invalid(field, '不可写字段（可写：modelAliases/logRetentionDays）')
    }
  }
  const next = structuredClone(state.settings)
  if (payload.modelAliases !== undefined) {
    const raw = payload.modelAliases
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
      return invalid('modelAliases', '必须是对象')
    }
    const entries = Object.entries(raw as Record<string, unknown>)
    if (entries.length > MAX_ALIASES) {
      return invalid('modelAliases', `最多 ${MAX_ALIASES} 条`, entries.length)
    }
    const aliases: Record<string, string> = {}
    for (const [alias, target] of entries) {
      const cleanAlias = alias.trim()
      const cleanTarget = typeof target === 'string' ? target.trim() : ''
      if (!cleanAlias) return invalid(`modelAliases.${alias}`, '别名不能为空')
      if (!cleanTarget) return invalid(`modelAliases.${alias}`, '目标模型不能为空', cleanTarget)
      aliases[cleanAlias] = cleanTarget
    }
    next.modelAliases = aliases
  }
  if (payload.logRetentionDays !== undefined) {
    const value = payload.logRetentionDays
    if (typeof value !== 'number' || !Number.isInteger(value)) {
      return invalid('logRetentionDays', '必须是整数', value)
    }
    if (value < RETENTION_MIN || value > RETENTION_MAX) {
      return invalid('logRetentionDays', `必须在 ${RETENTION_MIN}..${RETENTION_MAX} 之间`, value)
    }
    next.logRetentionDays = value
  }
  state.settings = next
  return { status: 200, body: structuredClone(next) }
}

function handleModels(state: GatewayMockState, url: URL): GatewayMockResult {
  const refreshRaw = (url.searchParams.get('refresh') ?? '').trim().toLowerCase()
  const refresh = refreshRaw === 'true' || refreshRaw === '1'
  if (refresh && state.modelsProbeFails) {
    const staticModels = state.models.filter((model) => model.source === 'static')
    return {
      status: 200,
      body: {
        models: staticModels.length > 0 ? staticModels : state.models,
        fetchedAt: iso(0),
        source: 'static',
      } satisfies ModelsResponse,
    }
  }
  return {
    status: 200,
    body: {
      models: state.models,
      fetchedAt: iso(0),
      source: refresh ? 'upstream' : 'cache',
    } satisfies ModelsResponse,
  }
}

/** 未命中返回 null，由主 mock 继续走自己的 404。 */
export function handleGatewayMock(
  state: GatewayMockState,
  request: GatewayMockRequest,
): GatewayMockResult | null {
  const url = new URL(request.path, 'http://mock.local')
  const path = url.pathname
  const method = request.method.toUpperCase()

  const keyResult = handleKeys(state, path, method, url, request.body)
  if (keyResult) return keyResult

  if (path === '/api/logs' && method === 'GET') return handleLogs(state, url)

  if (path.startsWith('/api/stats/') && method === 'GET') return handleStats(state, path, url)

  if (path === '/api/models' && method === 'GET') return handleModels(state, url)

  if (path === '/api/gateway/settings' && (method === 'GET' || method === 'PUT')) {
    return handleGatewaySettings(state, method, request.body)
  }

  return null
}
