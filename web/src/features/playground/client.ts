import { ApiError, getAdminToken } from '../../lib/api'
import { handleMockPlayground, isMockEnabled } from '../../lib/mock'
import type { PlaygroundChatRequest } from '../../lib/types'
import { nativeErrorMessage, splitSseFrames } from './sse'

const API_BASE = (import.meta.env.VITE_API_BASE ?? '').replace(/\/+$/, '')

export interface PlaygroundStreamOptions {
  signal?: AbortSignal
  /** 收到一条 SSE `data:` 负载（JSON 字符串或 `[DONE]`）。 */
  onEvent: (data: string) => void
}

function nativeError(status: number, body: unknown): ApiError {
  const parsed = nativeErrorMessage(body)
  if (parsed) return new ApiError(status, parsed.code ?? 'upstream_error', parsed.message)
  return new ApiError(status, 'upstream_error', `请求失败（HTTP ${status}）`)
}

function abortError(): DOMException {
  return new DOMException('Aborted', 'AbortError')
}

/**
 * 测试台流式客户端。
 *
 * - 真实环境：POST /api/playground/chat（`stream:true`），按 SSE 空行分帧后逐条回调；
 * - mock：由 `handleMockPlayground` 产出同样的 `data:` 序列，按 chunkDelayMs 节奏喂给 UI；
 * - 中断：AbortSignal 触发后立刻停止读取并抛 AbortError，由页面显示“已中断”。
 */
export async function streamPlaygroundChat(
  payload: PlaygroundChatRequest,
  options: PlaygroundStreamOptions,
): Promise<void> {
  if (isMockEnabled()) {
    const result = await handleMockPlayground(payload, options.signal)
    if (result.status >= 400) throw nativeError(result.status, result.body)
    if (result.body !== undefined && result.events.length === 0) {
      // 非流式 mock：直接把整段回答作为一条 message 帧喂给上层
      options.onEvent(JSON.stringify(result.body))
      return
    }
    for (const event of result.events) {
      if (options.signal?.aborted) throw abortError()
      if (result.chunkDelayMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, result.chunkDelayMs))
      }
      if (options.signal?.aborted) throw abortError()
      options.onEvent(event)
    }
    return
  }

  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  }
  const token = getAdminToken()
  if (token) headers.Authorization = `Bearer ${token}`

  let response: Response
  try {
    response = await fetch(`${API_BASE}/api/playground/chat`, {
      method: 'POST',
      headers,
      body: JSON.stringify(payload),
      signal: options.signal,
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError(0, 'network_error', '无法连接本机服务（127.0.0.1:7870）')
  }

  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw nativeError(response.status, body)
  }

  const reader = response.body?.getReader()
  if (!reader) throw new ApiError(0, 'network_error', '无法读取流式响应')

  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    if (options.signal?.aborted) {
      await reader.cancel().catch(() => undefined)
      throw abortError()
    }
    buffer += decoder.decode(value, { stream: true })
    const { events, rest } = splitSseFrames(buffer)
    buffer = rest
    for (const event of events) options.onEvent(event)
  }
}
