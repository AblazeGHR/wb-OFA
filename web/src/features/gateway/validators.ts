import type { KeyCreateRequest } from '../../lib/types'

/** 创建密钥表单的草稿（全部字符串，便于输入框直接绑定）。 */
export interface KeyDraft {
  name: string
  variantLimit: '' | 'cn' | 'ai'
  tokenQuota: string
  maxIps: string
  expiresAt: string
  ipAllowlist: string
  modelAllowlist: string
}

export const EMPTY_KEY_DRAFT: KeyDraft = {
  name: '',
  variantLimit: '',
  tokenQuota: '',
  maxIps: '',
  expiresAt: '',
  ipAllowlist: '',
  modelAllowlist: '',
}

export const NAME_MAX = 64
export const MAX_IPS_MAX = 1_000
export const TOKEN_QUOTA_MAX = 1_000_000_000
export const MAX_ALIASES = 100
export const RETENTION_MIN = 1
export const RETENTION_MAX = 365

const IPV4_WITH_CIDR = /^(\d{1,3}\.){3}\d{1,3}(\/\d{1,2})?$/

export function parseOptionalInt(
  raw: string,
  bounds: { min: number; max: number; field: string },
): { ok: true; value: number | null } | { ok: false; problem: string } {
  const text = raw.trim()
  if (!text) return { ok: true, value: null }
  if (!/^\d+$/.test(text)) {
    return { ok: false, problem: `${bounds.field} 必须是整数或留空` }
  }
  const value = Number(text)
  if (value < bounds.min || value > bounds.max) {
    return { ok: false, problem: `${bounds.field} 必须在 ${bounds.min}..${bounds.max} 之间` }
  }
  return { ok: true, value }
}

/** `datetime-local` 值 → ISO；必须晚于当前时间（与后端一致）。 */
export function parseExpires(
  raw: string,
): { ok: true; value: string | null } | { ok: false; problem: string } {
  const text = raw.trim()
  if (!text) return { ok: true, value: null }
  const moment = new Date(text)
  if (Number.isNaN(moment.getTime())) {
    return { ok: false, problem: 'expiresAt 无法解析为时间' }
  }
  if (moment.getTime() <= Date.now()) {
    return { ok: false, problem: 'expiresAt 必须是未来时间' }
  }
  return { ok: true, value: moment.toISOString() }
}

function parseLines(raw: string): string[] {
  return raw
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
}

export function parseIpLines(
  raw: string,
): { ok: true; value: string[] } | { ok: false; problem: string } {
  const lines = parseLines(raw)
  if (lines.length > 100) return { ok: false, problem: 'ipAllowlist 最多 100 项' }
  for (const [index, line] of lines.entries()) {
    const looksIpv6 = line.includes(':')
    if (!looksIpv6 && !IPV4_WITH_CIDR.test(line)) {
      return { ok: false, problem: `ipAllowlist 第 ${index + 1} 行不是合法的 IP 或 CIDR` }
    }
    if (looksIpv6 && !/^[0-9a-fA-F:]+\/\d{1,3}$|^[0-9a-fA-F:]+$/.test(line)) {
      return { ok: false, problem: `ipAllowlist 第 ${index + 1} 行不是合法的 IPv6 地址` }
    }
  }
  return { ok: true, value: [...new Set(lines)] }
}

export function parseModelLines(
  raw: string,
): { ok: true; value: string[] } | { ok: false; problem: string } {
  const lines = parseLines(raw)
  if (lines.length > 200) return { ok: false, problem: 'modelAllowlist 最多 200 项' }
  for (const [index, line] of lines.entries()) {
    if (line.length > 128) {
      return { ok: false, problem: `modelAllowlist 第 ${index + 1} 行超过 128 字符` }
    }
  }
  return { ok: true, value: [...new Set(lines)] }
}

/** 表单 → 创建请求；问题一次给全，便于在弹窗里逐条展示。 */
export function buildKeyPayload(
  draft: KeyDraft,
): { ok: true; payload: KeyCreateRequest } | { ok: false; problems: string[] } {
  const problems: string[] = []

  const name = draft.name.trim()
  if (!name) problems.push(`name 必填（1-${NAME_MAX} 字符）`)
  else if (name.length > NAME_MAX) problems.push(`name 最长 ${NAME_MAX} 字符`)

  const quota = parseOptionalInt(draft.tokenQuota, {
    min: 1,
    max: TOKEN_QUOTA_MAX,
    field: 'tokenQuota',
  })
  if (!quota.ok) problems.push(quota.problem)

  const maxIps = parseOptionalInt(draft.maxIps, { min: 1, max: MAX_IPS_MAX, field: 'maxIps' })
  if (!maxIps.ok) problems.push(maxIps.problem)

  const expires = parseExpires(draft.expiresAt)
  if (!expires.ok) problems.push(expires.problem)

  const ips = parseIpLines(draft.ipAllowlist)
  if (!ips.ok) problems.push(ips.problem)

  const models = parseModelLines(draft.modelAllowlist)
  if (!models.ok) problems.push(models.problem)

  if (problems.length > 0) return { ok: false, problems }

  return {
    ok: true,
    payload: {
      name,
      variantLimit: draft.variantLimit === '' ? null : draft.variantLimit,
      expiresAt: expires.ok ? expires.value : null,
      maxIps: maxIps.ok ? maxIps.value : null,
      tokenQuota: quota.ok ? quota.value : null,
      ipAllowlist: ips.ok ? ips.value : [],
      modelAllowlist: models.ok ? models.value : [],
    },
  }
}

/* ── 网关设置：模型别名 + 保留天数 ─────────────────────── */

export interface AliasRow {
  /** 仅用于 React key，不参与提交。 */
  key: string
  alias: string
  target: string
}

export function validateAliasRows(
  rows: AliasRow[],
): { ok: true; aliases: Record<string, string> } | { ok: false; problems: string[] } {
  const problems: string[] = []
  if (rows.length > MAX_ALIASES) problems.push(`模型别名最多 ${MAX_ALIASES} 条`)
  const aliases: Record<string, string> = {}
  const seen = new Set<string>()
  for (const [index, row] of rows.entries()) {
    const alias = row.alias.trim()
    const target = row.target.trim()
    if (!alias) problems.push(`第 ${index + 1} 行别名不能为空`)
    else if (!target) problems.push(`别名 ${alias} 的目标模型不能为空`)
    else {
      if (seen.has(alias)) problems.push(`别名 ${alias} 重复`)
      seen.add(alias)
      aliases[alias] = target
    }
  }
  if (problems.length > 0) return { ok: false, problems }
  return { ok: true, aliases }
}

export function parseRetention(
  raw: string,
  bounds: { min: number; max: number } = { min: RETENTION_MIN, max: RETENTION_MAX },
): { ok: true; value: number } | { ok: false; problem: string } {
  const text = raw.trim()
  if (!text) return { ok: false, problem: 'logRetentionDays 必填' }
  if (!/^\d+$/.test(text)) return { ok: false, problem: 'logRetentionDays 必须是整数' }
  const value = Number(text)
  if (value < bounds.min || value > bounds.max) {
    return { ok: false, problem: `logRetentionDays 必须在 ${bounds.min}..${bounds.max} 之间` }
  }
  return { ok: true, value }
}

export function aliasRowsFrom(aliases: Record<string, string>): AliasRow[] {
  return Object.entries(aliases).map(([alias, target], index) => ({
    key: `alias-${index}-${alias}`,
    alias,
    target,
  }))
}
