/** `/api/token-stats/*` 的 mock：确定性数据 + 扫描中/空数据/409 场景。 */
import type {
  TokenCounts,
  TokenDailyRow,
  TokenSessionRow,
  TokenSourceRow,
  TokenSourceStatus,
} from './types'

export interface TokenStatsMockOptions {
  /** 空数据（totals=0、无会话/项目）。 */
  empty?: boolean
  /** 正在扫描（refresh 会 409 scan_in_progress）。 */
  scanning?: boolean
  /** 生成多少天数据（默认 30）。 */
  days?: number
  lastError?: string | null
}

export interface TokenStatsMockState {
  empty: boolean
  scanning: boolean
  days: number
  lastError: string | null
  generatedAt: string
  lastScan: Record<string, unknown> | null
  cache: { exists: boolean; sizeBytes: number; ageSec: number | null }
}

export interface TokenStatsMockResult {
  status: number
  body: unknown
}

const SOURCES: TokenSourceStatus[] = [
  { key: 'codebuddy-cli', kind: 'cli', supported: true, reason: '', files: 34, records: 812 },
  { key: 'workbuddy-cn', kind: 'workbuddy', supported: true, reason: '', files: 21, records: 465 },
  { key: 'workbuddy-ai', kind: 'workbuddy', supported: false, reason: 'data dir not found', files: 0, records: 0 },
  { key: 'vscode', kind: 'vscode', supported: false, reason: 'no session files', files: 0, records: 0 },
]

const MODELS = ['claude-sonnet-4', 'gpt-5-codex', 'hunyuan-large']
const PROJECTS = ['ofa-web', 'workbuddy-switch', 'inbox']

function iso(offsetMs = 0): string {
  return new Date(Date.now() + offsetMs).toISOString()
}

function dayKey(offsetDays: number): string {
  const moment = new Date()
  moment.setDate(moment.getDate() + offsetDays)
  return moment.toISOString().slice(0, 10)
}

function zeroCounts(): TokenCounts {
  return {
    total: 0,
    input: 0,
    output: 0,
    cacheRead: 0,
    cacheWrite: 0,
    uncachedInput: 0,
    records: 0,
    cacheHitRate: null,
  }
}

function counts(total: number, records: number): TokenCounts {
  const input = Math.round(total * 0.7)
  const output = total - input
  const cacheRead = Math.round(input * 0.35)
  return {
    total,
    input,
    output,
    cacheRead,
    cacheWrite: Math.round(input * 0.05),
    uncachedInput: input - cacheRead,
    records,
    cacheHitRate: input > 0 ? Number((cacheRead / input).toFixed(4)) : null,
  }
}

function rowCounts(state: TokenStatsMockState, day: string): TokenCounts {
  if (state.empty) return zeroCounts()
  const index = Math.abs([...day].reduce((acc, char) => acc + char.charCodeAt(0), 0)) % 7
  const total = 12_000 + index * 4_500
  return counts(total, 8 + index * 3)
}

export function createTokenStatsMockState(options: TokenStatsMockOptions = {}): TokenStatsMockState {
  return {
    empty: options.empty ?? false,
    scanning: options.scanning ?? false,
    days: options.days ?? 30,
    lastError: options.lastError ?? null,
    generatedAt: iso(-15 * 60_000),
    lastScan: {
      startedAt: iso(-16 * 60_000),
      durationMs: 1_840,
      files: 55,
      changed: 6,
      unchanged: 49,
      removed: 0,
      duplicates: 3,
      deduped: 1,
      parseErrors: 1,
      cacheBytes: 1_843_200,
      cacheRebuilt: false,
    },
    cache: { exists: true, sizeBytes: 1_843_200, ageSec: 900 },
  }
}

function range(state: TokenStatsMockState, days: number): string[] {
  const clamped = Math.min(Math.max(days, 7), Math.max(state.days, 7))
  return Array.from({ length: clamped }, (_, index) => dayKey(index - clamped + 1))
}

function sumCounts(rows: TokenCounts[]): TokenCounts {
  const base = zeroCounts()
  for (const row of rows) {
    base.total += row.total
    base.input += row.input
    base.output += row.output
    base.cacheRead += row.cacheRead
    base.cacheWrite += row.cacheWrite
    base.uncachedInput += row.uncachedInput
    base.records += row.records
  }
  base.cacheHitRate = base.input > 0 ? Number((base.cacheRead / base.input).toFixed(4)) : null
  return base
}

function sourceRows(dayRows: TokenDailyRow[]): TokenSourceRow[] {
  return SOURCES.map((source) => {
    if (!source.supported) {
      return { ...source, ...zeroCounts(), parseErrors: 0 }
    }
    const share = sumCounts(dayRows.map((row) => row.bySource[source.key] ?? zeroCounts()))
    return { ...source, ...share, parseErrors: 0 }
  })
}

function dailyRow(state: TokenStatsMockState, day: string): TokenDailyRow {
  const countsRow = rowCounts(state, day)
  if (state.empty) {
    return { date: day, ...countsRow, bySource: {}, byModel: {} }
  }
  const bySource: Record<string, TokenCounts> = {
    'codebuddy-cli': counts(Math.round(countsRow.total * 0.6), Math.round(countsRow.records * 0.6)),
    'workbuddy-cn': counts(Math.round(countsRow.total * 0.4), countsRow.records - Math.round(countsRow.records * 0.6)),
  }
  const byModel: Record<string, TokenCounts> = {
    [MODELS[0]]: counts(Math.round(countsRow.total * 0.5), Math.round(countsRow.records / 2)),
    [MODELS[1]]: counts(Math.round(countsRow.total * 0.3), Math.round(countsRow.records / 3)),
    [MODELS[2]]: counts(countsRow.total - Math.round(countsRow.total * 0.5) - Math.round(countsRow.total * 0.3), 1),
  }
  return { date: day, ...countsRow, bySource, byModel }
}

export function tokenStatsStatusPayload(state: TokenStatsMockState): Record<string, unknown> {
  const dayRows = range(state, state.days).map((day) => dailyRow(state, day))
  return {
    ready: !state.empty,
    loaded: true,
    scanning: state.scanning,
    cacheRebuilt: false,
    cache: { file: 'tokenstats-cache.json', version: 1, ...state.cache },
    lastScan: state.lastScan,
    lastError: state.lastError,
    sources: SOURCES,
    totals: sumCounts(dayRows),
    files: state.empty ? 0 : 55,
    generatedAt: state.generatedAt,
    checkedAt: iso(0),
  }
}

export function tokenStatsOverviewPayload(state: TokenStatsMockState, days: number): Record<string, unknown> {
  const daysList = range(state, days)
  const rows = daysList.map((day) => dailyRow(state, day))
  const totals = sumCounts(rows)
  const models = MODELS.map((model, index) => {
    const summed = sumCounts(rows.map((row) => row.byModel[model] ?? zeroCounts()))
    return { key: model, ...summed, _index: index }
  })
    .sort((left, right) => right.total - left.total)
    .map(({ _index, ...rest }) => rest)
  const projects = PROJECTS.map((project, index) => ({
    key: project,
    ...counts(Math.max(0, Math.round(totals.total * (0.5 - index * 0.15))), Math.max(0, 20 - index * 5)),
  }))
  return {
    generatedAt: state.generatedAt,
    rangeDays: daysList.length,
    from: daysList[0],
    to: daysList[daysList.length - 1],
    totals,
    sources: sourceRows(rows),
    models,
    projects,
    scan: { files: state.empty ? 0 : 55, parseErrors: 1 },
  }
}

export function tokenStatsDailyPayload(state: TokenStatsMockState, days: number): Record<string, unknown> {
  const daysList = range(state, days)
  return {
    generatedAt: state.generatedAt,
    rangeDays: daysList.length,
    from: daysList[0],
    to: daysList[daysList.length - 1],
    days: daysList.map((day) => dailyRow(state, day)),
  }
}

export function tokenStatsSessionsPayload(state: TokenStatsMockState, limit: number): Record<string, unknown> {
  const rows: TokenSessionRow[] = state.empty
    ? []
    : Array.from({ length: 24 }, (_, index) => {
        const total = 40_000 - index * 1_200
        const source = index % 3 === 0 ? 'workbuddy-cn' : 'codebuddy-cli'
        return {
          sessionId: `${source === 'workbuddy-cn' ? 'wb' : 'cli'}-session-${String(index + 1).padStart(2, '0')}`,
          source,
          project: PROJECTS[index % PROJECTS.length],
          ...counts(Math.max(2_000, total), 6 + index),
          lastUsedAt: iso(-(index + 1) * 3_600_000),
          lastTs: Date.now() - (index + 1) * 3_600_000,
        }
      })
  rows.sort((left, right) => right.total - left.total)
  return { generatedAt: state.generatedAt, total: rows.length, sessions: rows.slice(0, limit) }
}

export function tokenStatsProjectsPayload(state: TokenStatsMockState, limit: number): Record<string, unknown> {
  const projects = state.empty
    ? []
    : PROJECTS.map((name, index) => ({
        name,
        ...counts(120_000 - index * 30_000, 120 - index * 30),
        sessions: 12 - index * 3,
      }))
  return { generatedAt: state.generatedAt, total: projects.length, projects: projects.slice(0, limit) }
}

/** job 完成时调用：结束扫描并刷新快照时间。 */
export function markTokenStatsScanDone(state: TokenStatsMockState): void {
  state.scanning = false
  state.generatedAt = iso(0)
  state.cache = { exists: true, sizeBytes: state.cache.sizeBytes, ageSec: 0 }
  state.lastScan = {
    startedAt: iso(-1_500),
    durationMs: 1_240,
    files: 56,
    changed: 2,
    unchanged: 54,
    removed: 0,
    duplicates: 0,
    deduped: 0,
    parseErrors: 0,
    cacheBytes: state.cache.sizeBytes,
    cacheRebuilt: false,
  }
}
