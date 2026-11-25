import { beforeEach, describe, expect, it } from 'vitest'
import { ApiError } from '../../lib/api'
import { resetMock } from '../../lib/mock'
import type { PlaygroundChatRequest } from '../../lib/types'
import { streamPlaygroundChat } from './client'
import { initialStream, reduceSse } from './sse'

function payload(patch: Partial<PlaygroundChatRequest> = {}): PlaygroundChatRequest {
  return {
    model: 'hunyuan-large',
    messages: [{ role: 'user', content: '你好' }],
    stream: true,
    ...patch,
  }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

describe('streamPlaygroundChat（mock 通道）', () => {
  it('逐条投递 SSE 事件，能拼出完整回答与 usage', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      playground: { chunks: 4, answer: '一二三四', chunkDelayMs: 0, includeCredit: true },
    })
    let state = initialStream()
    await streamPlaygroundChat(payload(), {
      onEvent: (data) => {
        state = reduceSse(state, data)
      },
    })
    expect(state.text).toBe('一二三四')
    expect(state.usage?.credit).toBe(2)
    expect(state.done).toBe(true)
  })

  it('中断后抛 AbortError，并停止后续事件', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      playground: { chunks: 40, answer: 'x'.repeat(400), chunkDelayMs: 5 },
    })
    const controller = new AbortController()
    let received = 0
    const promise = streamPlaygroundChat(payload(), {
      signal: controller.signal,
      onEvent: () => {
        received += 1
        if (received === 2) controller.abort()
      },
    })
    await expect(promise).rejects.toMatchObject({ name: 'AbortError' })
    expect(received).toBe(2)
  })

  it('非流式请求一次性返回整段回答', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      playground: { answer: '整段回答', chunkDelayMs: 0 },
    })
    let state = initialStream()
    await streamPlaygroundChat(payload({ stream: false }), {
      onEvent: (data) => {
        state = reduceSse(state, data)
      },
    })
    expect(state.text).toBe('整段回答')
    expect(state.usage).not.toBeNull()
  })

  it('未知模型抛原生错误（status + code）', async () => {
    resetMock({ enabled: true, latencyMs: 0 })
    const error = await streamPlaygroundChat(payload({ model: 'not-exist' }), {
      onEvent: () => undefined,
    }).catch((reason: unknown) => reason)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 404, code: 'model_not_found' })
  })
})
