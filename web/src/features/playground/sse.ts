import type { ChatUsage } from '../../lib/types'

/** 流式/非流式响应的累计状态。 */
export interface StreamSnapshot {
  text: string
  usage: ChatUsage | null
  /** 本次真实扣费；缺失表示上游没给（不是 0）。 */
  credit: number | null
  error: { message: string; code: string | null } | null
  done: boolean
}

export function initialStream(): StreamSnapshot {
  return { text: '', usage: null, credit: null, error: null, done: false }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function parseUsage(raw: unknown): ChatUsage | null {
  const usage = asRecord(raw)
  if (!usage) return null
  const prompt = asNumber(usage.prompt_tokens) ?? 0
  const completion = asNumber(usage.completion_tokens) ?? 0
  const total = asNumber(usage.total_tokens) ?? prompt + completion
  const credit =
    asNumber(usage.credit) ?? asNumber(usage.credits) ?? null
  return {
    promptTokens: prompt,
    completionTokens: completion,
    totalTokens: total,
    credit,
  }
}

function pickCredit(payload: Record<string, unknown>, usage: ChatUsage | null): number | null {
  if (usage && usage.credit !== null && usage.credit !== undefined) return usage.credit
  return asNumber(payload.credit) ?? asNumber(payload.credits) ?? null
}

/**
 * 归约一条 SSE `data:` 负载。
 *
 * 兼容 OpenAI chat.completion.chunk（choices[].delta.content）与非流式
 * chat.completion（choices[].message.content）；usage/credit 取末帧，缺失保持 null。
 */
export function reduceSse(state: StreamSnapshot, data: string): StreamSnapshot {
  const text = data.trim()
  if (!text) return state
  if (text === '[DONE]') return { ...state, done: true }

  let payload: Record<string, unknown> | null = null
  try {
    payload = asRecord(JSON.parse(text))
  } catch {
    return state
  }
  if (!payload) return state

  const errorRaw = asRecord(payload.error)
  if (errorRaw) {
    return {
      ...state,
      error: {
        message: typeof errorRaw.message === 'string' ? errorRaw.message : '上游返回错误',
        code: typeof errorRaw.code === 'string' ? errorRaw.code : (typeof errorRaw.type === 'string' ? errorRaw.type : null),
      },
    }
  }

  const usage = parseUsage(payload.usage)
  const credit = pickCredit(payload, usage ?? state.usage)

  let delta = ''
  const choices = Array.isArray(payload.choices) ? payload.choices : []
  const first = asRecord(choices[0])
  if (first) {
    const deltaRaw = asRecord(first.delta)
    if (deltaRaw && typeof deltaRaw.content === 'string') delta = deltaRaw.content
    const messageRaw = asRecord(first.message)
    if (!delta && messageRaw && typeof messageRaw.content === 'string') delta = messageRaw.content
  }

  return {
    text: state.text + delta,
    usage: usage ?? state.usage,
    credit,
    error: state.error,
    done: state.done,
  }
}

/** 把响应体切成 SSE 事件（按空行分帧），返回 `data:` 负载列表。 */
export function splitSseFrames(buffer: string): { events: string[]; rest: string } {
  const events: string[] = []
  let rest = buffer
  let index = rest.indexOf('\n\n')
  while (index >= 0) {
    const frame = rest.slice(0, index)
    rest = rest.slice(index + 2)
    const data = frame
      .split('\n')
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n')
    if (data) events.push(data)
    index = rest.indexOf('\n\n')
  }
  return { events, rest }
}

/** 解析协议原生错误体（/v1 与 playground 的 4xx/5xx）。 */
export function nativeErrorMessage(payload: unknown): { message: string; code: string | null } | null {
  const body = asRecord(payload)
  const error = body ? asRecord(body.error) : null
  if (!error) return null
  const message = typeof error.message === 'string' ? error.message : '请求失败'
  const code =
    typeof error.code === 'string' ? error.code : typeof error.type === 'string' ? error.type : null
  return { message, code }
}
