import type {
  CreditsSettings,
  ScheduleKind,
  ScheduleTimes,
  Settings,
  SettingsPatch,
} from '../../lib/types'

/** 三组调度任务的展示顺序：签到 → 保活 → 活跃。 */
export const SCHEDULE_KINDS: ScheduleKind[] = ['checkin', 'keepalive', 'active']

export const SCHEDULE_LABEL: Record<ScheduleKind, string> = {
  checkin: '签到',
  keepalive: '保活',
  active: '活跃',
}

export const SCHEDULE_HINT: Record<ScheduleKind, string> = {
  checkin: '每天在设定时刻自动签到，领取积分',
  keepalive: '定时保活，避免凭据长时间闲置失效',
  active: '按调度模拟活跃，降低被风控的概率',
}

/** 契约约束：每组最多 6 个时刻。 */
export const MAX_TIMES_PER_SCHEDULE = 6

/** 与后端 settings_store 的校验范围严格一致。 */
export const CACHE_TTL_MIN_SEC = 0
export const CACHE_TTL_MAX_SEC = 3_600
export const STALE_MIN_SEC = 60
export const STALE_MAX_SEC = 86_400
export const AUTO_REFRESH_MIN_MINUTES = 0
export const AUTO_REFRESH_MAX_MINUTES = 1_440

const TIME_PATTERN = /^([01]\d|2[0-3]):[0-5]\d$/
const TIME_INPUT_PATTERN = /^(\d{1,2})(?::(\d{1,2}))?$/

export function isValidTime(value: string): boolean {
  return TIME_PATTERN.test(value)
}

/** 输入框即时校验：接受 `9` / `09` / `9:30` / `09:30`，统一成 `HH:MM`。 */
export function parseTimeInput(
  raw: string,
): { ok: true; value: string } | { ok: false; message: string } {
  const text = raw.trim()
  if (text.length === 0) return { ok: false, message: '请输入时刻（如 09:30）' }
  const match = TIME_INPUT_PATTERN.exec(text)
  if (!match) return { ok: false, message: '格式应为 HH:MM（如 09:30）' }

  const hour = Number(match[1])
  const minute = match[2] === undefined ? 0 : Number(match[2])
  if (hour > 23) return { ok: false, message: '小时需在 0-23 之间' }
  if (minute > 59) return { ok: false, message: '分钟需在 0-59 之间' }

  return {
    ok: true,
    value: `${hour.toString().padStart(2, '0')}:${minute.toString().padStart(2, '0')}`,
  }
}

/** 去重 + 升序；非法格式直接丢弃（HH:MM 字符串排序即时间排序）。 */
export function normalizeTimes(times: string[]): string[] {
  return [...new Set(times.filter(isValidTime))].sort((left, right) => left.localeCompare(right))
}

export function addTime(times: string[], value: string): string[] {
  if (!isValidTime(value)) return normalizeTimes(times)
  return normalizeTimes([...times, value])
}

export function removeTime(times: string[], value: string): string[] {
  return times.filter((time) => time !== value)
}

export function scheduleOf(settings: Settings, kind: ScheduleKind): ScheduleTimes {
  return settings.scheduler[kind]
}

export function parseSecondsInput(
  raw: string,
  bounds: { min: number; max: number } = { min: CACHE_TTL_MIN_SEC, max: CACHE_TTL_MAX_SEC },
): { ok: true; value: number } | { ok: false; message: string } {
  const text = raw.trim()
  if (text.length === 0) return { ok: false, message: '请输入秒数' }
  if (!/^\d+$/.test(text)) return { ok: false, message: '只能是整数秒' }
  const value = Number(text)
  if (value < bounds.min) return { ok: false, message: `不能小于 ${bounds.min} 秒` }
  if (value > bounds.max) return { ok: false, message: `不能大于 ${bounds.max} 秒（24 小时）` }
  return { ok: true, value }
}

export function parseMinutesInput(
  raw: string,
): { ok: true; value: number } | { ok: false; message: string } {
  const text = raw.trim()
  if (text.length === 0) return { ok: false, message: '请输入分钟数（0 = 关闭）' }
  if (!/^\d+$/.test(text)) return { ok: false, message: '只能是非负整数分钟' }
  const value = Number(text)
  if (!Number.isInteger(value)) return { ok: false, message: '只能是非负整数分钟' }
  if (value < AUTO_REFRESH_MIN_MINUTES) {
    return { ok: false, message: `不能小于 ${AUTO_REFRESH_MIN_MINUTES} 分钟` }
  }
  if (value > AUTO_REFRESH_MAX_MINUTES) {
    return { ok: false, message: `不能大于 ${AUTO_REFRESH_MAX_MINUTES} 分钟（24 小时）` }
  }
  return { ok: true, value }
}

/** 后端不接受的组合提前拦住：开启却没有时刻、超过 6 个时刻、秒数/周期越界。 */
export function validateSettingsDraft(draft: Settings): string[] {
  const problems: string[] = []

  for (const kind of SCHEDULE_KINDS) {
    const group = draft.scheduler[kind]
    const label = SCHEDULE_LABEL[kind]
    // 后端要求 times 非空（即便 enabled=false），这里提前拦住
    if (group.times.length === 0) {
      problems.push(`${label}至少需要 1 个时刻`)
    }
    if (group.times.length > MAX_TIMES_PER_SCHEDULE) {
      problems.push(`${label}最多 ${MAX_TIMES_PER_SCHEDULE} 个时刻`)
    }
    if (group.times.some((time) => !isValidTime(time))) {
      problems.push(`${label}存在非法时刻`)
    }
  }

  const { cacheTtlSec, staleSec } = draft.credits
  if (
    !Number.isInteger(cacheTtlSec) ||
    cacheTtlSec < CACHE_TTL_MIN_SEC ||
    cacheTtlSec > CACHE_TTL_MAX_SEC
  ) {
    problems.push(`缓存有效期需在 ${CACHE_TTL_MIN_SEC}-${CACHE_TTL_MAX_SEC} 秒之间`)
  }
  if (!Number.isInteger(staleSec) || staleSec < STALE_MIN_SEC || staleSec > STALE_MAX_SEC) {
    problems.push(`过期阈值需在 ${STALE_MIN_SEC}-${STALE_MAX_SEC} 秒之间`)
  }
  const autoRefreshMinutes = draft.credits.autoRefreshMinutes
  if (
    !Number.isInteger(autoRefreshMinutes) ||
    autoRefreshMinutes < AUTO_REFRESH_MIN_MINUTES ||
    autoRefreshMinutes > AUTO_REFRESH_MAX_MINUTES
  ) {
    problems.push(
      `自动刷新周期需在 ${AUTO_REFRESH_MIN_MINUTES}-${AUTO_REFRESH_MAX_MINUTES} 分钟之间（0 = 关闭）`,
    )
  }

  return problems
}

function sameTimes(left: string[], right: string[]): boolean {
  const a = normalizeTimes(left)
  const b = normalizeTimes(right)
  return a.length === b.length && a.every((value, index) => value === b[index])
}

/**
 * 计算改动项：只返回真正变化的段/字段。
 *
 * scheduler 里某组任意字段变化时提交完整组（enabled/times 成对语义）；
 * credits 逐字段比较，只发改动的那个。
 */
export function diffSettings(current: Settings, draft: Settings): SettingsPatch {
  const patch: SettingsPatch = {}
  const scheduler: NonNullable<SettingsPatch['scheduler']> = {}

  for (const kind of SCHEDULE_KINDS) {
    const next = draft.scheduler[kind]
    const previous = current.scheduler[kind]
    if (next.enabled !== previous.enabled || !sameTimes(next.times, previous.times)) {
      scheduler[kind] = { enabled: next.enabled, times: normalizeTimes(next.times) }
    }
  }
  if (Object.keys(scheduler).length > 0) patch.scheduler = scheduler

  const credits: Partial<CreditsSettings> = {}
  if (draft.credits.cacheTtlSec !== current.credits.cacheTtlSec) {
    credits.cacheTtlSec = draft.credits.cacheTtlSec
  }
  if (draft.credits.staleSec !== current.credits.staleSec) {
    credits.staleSec = draft.credits.staleSec
  }
  if (draft.credits.autoRefreshMinutes !== current.credits.autoRefreshMinutes) {
    credits.autoRefreshMinutes = draft.credits.autoRefreshMinutes
  }
  if (Object.keys(credits).length > 0) patch.credits = credits

  return patch
}

/** 改动项数量（按叶子字段计），用于“N 项未保存”。 */
export function patchSize(patch: SettingsPatch): number {
  let size = 0
  if (patch.scheduler) {
    for (const kind of SCHEDULE_KINDS) {
      if (patch.scheduler[kind]) size += 1
    }
  }
  if (patch.credits) {
    if (patch.credits.cacheTtlSec !== undefined) size += 1
    if (patch.credits.staleSec !== undefined) size += 1
    if (patch.credits.autoRefreshMinutes !== undefined) size += 1
  }
  return size
}

export function cloneSettings(settings: Settings): Settings {
  return {
    scheduler: {
      checkin: { enabled: settings.scheduler.checkin.enabled, times: [...settings.scheduler.checkin.times] },
      keepalive: {
        enabled: settings.scheduler.keepalive.enabled,
        times: [...settings.scheduler.keepalive.times],
      },
      active: { enabled: settings.scheduler.active.enabled, times: [...settings.scheduler.active.times] },
    },
    credits: {
      cacheTtlSec: settings.credits.cacheTtlSec,
      staleSec: settings.credits.staleSec,
      autoRefreshMinutes: settings.credits.autoRefreshMinutes ?? 0,
    },
  }
}
