/**
 * 测试台 mock：与 `/api/playground/chat` 同形（OpenAI chat completions + SSE）。
 *
 * - 默认流式：role 帧 → 内容分片 →（可选）错误帧 → usage 帧 → [DONE]；
 * - usage/credit 缺失分别由 `includeUsage=false` / `includeCredit=false` 模拟；
 * - 非 2xx 用协议原生错误体（`{error:{message,type,code}}`）。
 */
import type { ChatMessage, ModelItem } from './types'

export interface PlaygroundMockOptions {
  /** 覆盖回答文本。 */
  answer?: string
  /** 分成多少片流式返回。 */
  chunks?: number
  includeUsage?: boolean
  includeCredit?: boolean
  /** 第 N 片之后注入错误帧（0 表示立刻报错）。 */
  errorAfter?: number
  errorMessage?: string
  errorCode?: string
  /** 每片之间的延迟（毫秒），0 表示一次性给完。 */
  chunkDelayMs?: number
  /** 非流式/首帧前的整体延迟（毫秒）。 */
  latencyMs?: number
}

export interface PlaygroundMockResult {
  status: number
  events: string[]
  body?: unknown
}

const DEFAULT_ANSWER =
  '这是测试台的 mock 回答：流式输出逐片返回，usage 与 credit 来自末帧；' +
  '没有真实上游请求，真实环境请由管理员在本地点击发送。'

function nativeError(message: string, code: string, type = 'invalid_request_error') {
  return { error: { message, type, code } }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function isMessage(value: unknown): value is ChatMessage {
  const message = asRecord(value)
  if (!message) return false
  const role = message.role
  return (
    (role === 'system' || role === 'user' || role === 'assistant') &&
    typeof message.content === 'string'
  )
}

function chunkText(text: string, chunks: number): string[] {
  const count = Math.max(1, Math.min(40, chunks))
  const size = Math.ceil(text.length / count)
  const parts: string[] = []
  for (let index = 0; index < text.length; index += size) {
    parts.push(text.slice(index, index + size))
  }
  return parts.length > 0 ? parts : ['']
}

function usageFor(payload: Record<string, unknown>, answer: string, includeCredit: boolean) {
  const messages = Array.isArray(payload.messages) ? (payload.messages as ChatMessage[]) : []
  const promptChars = messages.reduce((total, message) => total + message.content.length, 0)
  const promptTokens = Math.max(1, Math.round(promptChars / 4))
  const completionTokens = Math.max(1, Math.round(answer.length / 4))
  const usage: Record<string, unknown> = {
    prompt_tokens: promptTokens,
    completion_tokens: completionTokens,
    total_tokens: promptTokens + completionTokens,
  }
  if (includeCredit) usage.credit = 2
  return usage
}

export function handlePlaygroundMock(
  models: ModelItem[],
  payload: unknown,
  options: PlaygroundMockOptions = {},
): PlaygroundMockResult {
  const body = asRecord(payload)
  if (!body) {
    return { status: 400, events: [], body: nativeError('请求体必须是 JSON 对象', 'invalid_request') }
  }
  const model = typeof body.model === 'string' ? body.model.trim() : ''
  if (!model) {
    return { status: 400, events: [], body: nativeError('model 必填', 'invalid_request') }
  }
  if (!models.some((item) => item.id === model)) {
    return {
      status: 404,
      events: [],
      body: nativeError(`模型不存在：${model}`, 'model_not_found'),
    }
  }
  const messages = Array.isArray(body.messages) ? body.messages : []
  if (messages.length === 0 || !messages.every(isMessage)) {
    return {
      status: 400,
      events: [],
      body: nativeError('messages 必须是非空数组，且每项含 role/content', 'invalid_request'),
    }
  }

  const answer = options.answer ?? DEFAULT_ANSWER
  const includeUsage = options.includeUsage !== false
  const includeCredit = options.includeCredit !== false
  const usage = usageFor(body, answer, includeCredit)
  const stream = body.stream !== false

  if (!stream) {
    return {
      status: 200,
      events: [],
      body: {
        id: 'chatcmpl-mock',
        object: 'chat.completion',
        model,
        choices: [{ index: 0, message: { role: 'assistant', content: answer }, finish_reason: 'stop' }],
        ...(includeUsage ? { usage } : {}),
      },
    }
  }

  const parts = chunkText(answer, options.chunks ?? 12)
  const events: string[] = [JSON.stringify({ choices: [{ delta: { role: 'assistant', content: '' } }] })]

  const errorIndex = options.errorAfter
  const usable = errorIndex === undefined ? parts : parts.slice(0, Math.max(0, errorIndex))
  for (const part of usable) {
    events.push(JSON.stringify({ choices: [{ delta: { content: part } }] }))
  }

  if (errorIndex !== undefined) {
    events.push(
      JSON.stringify({
        error: {
          message: options.errorMessage ?? '上游流中断（mock）',
          type: 'api_error',
          code: options.errorCode ?? 'upstream_stream_aborted',
        },
      }),
    )
    events.push('[DONE]')
    return { status: 200, events }
  }

  if (includeUsage) events.push(JSON.stringify({ choices: [], usage }))
  events.push('[DONE]')
  return { status: 200, events }
}

export { DEFAULT_ANSWER }
