import { describe, expect, it } from 'vitest'
import { handlePlaygroundMock } from './mock-playground'
import type { ModelItem } from './types'

const MODELS: ModelItem[] = [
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
]

const payload = {
  model: 'hunyuan-large',
  messages: [{ role: 'user', content: '你好' }],
  stream: true,
}

describe('handlePlaygroundMock', () => {
  it('默认流式：role 帧 + 内容分片 + usage 帧 + DONE', () => {
    const result = handlePlaygroundMock(MODELS, payload, { chunks: 4, answer: 'abcdefgh' })
    expect(result.status).toBe(200)
    expect(result.events).toHaveLength(1 + 4 + 1 + 1)
    expect(result.events.at(-1)).toBe('[DONE]')

    const usageFrame = JSON.parse(result.events.at(-2) as string)
    expect(usageFrame.usage).toMatchObject({
      prompt_tokens: expect.any(Number),
      completion_tokens: expect.any(Number),
      credit: 2,
    })

    const text = result.events
      .filter((event) => event !== '[DONE]')
      .map((event) => {
        const parsed = JSON.parse(event)
        return parsed.choices?.[0]?.delta?.content ?? ''
      })
      .join('')
    expect(text).toBe('abcdefgh')
  })

  it('includeCredit=false 时不带 credit（UI 应显示未提供）', () => {
    const result = handlePlaygroundMock(MODELS, payload, { includeCredit: false })
    const usageFrame = JSON.parse(result.events.at(-2) as string)
    expect(usageFrame.usage.credit).toBeUndefined()
  })

  it('includeUsage=false 时没有 usage 帧', () => {
    const result = handlePlaygroundMock(MODELS, payload, { includeUsage: false, chunks: 2 })
    expect(result.events.at(-1)).toBe('[DONE]')
    expect(result.events.some((event) => event.includes('"usage"'))).toBe(false)
  })

  it('errorAfter 注入错误帧并结束流', () => {
    const result = handlePlaygroundMock(MODELS, payload, {
      chunks: 6,
      errorAfter: 2,
      errorMessage: '上游超时',
      errorCode: 'upstream_timeout',
    })
    const errorFrame = result.events.find((event) => event.includes('"error"'))
    expect(errorFrame).toBeTruthy()
    expect(JSON.parse(errorFrame as string).error).toMatchObject({
      message: '上游超时',
      code: 'upstream_timeout',
    })
    expect(result.events.at(-1)).toBe('[DONE]')
  })

  it('非流式返回整段 message', () => {
    const result = handlePlaygroundMock(MODELS, { ...payload, stream: false }, { answer: '整段' })
    expect(result.status).toBe(200)
    expect(result.events).toEqual([])
    const body = result.body as { choices: Array<{ message: { content: string } }>; usage: unknown }
    expect(body.choices[0].message.content).toBe('整段')
    expect(body.usage).toBeTruthy()
  })

  it('未知模型 404、缺 messages 400，都用原生错误体', () => {
    const notFound = handlePlaygroundMock(MODELS, { ...payload, model: 'nope' })
    expect(notFound.status).toBe(404)
    expect(notFound.body).toMatchObject({ error: { code: 'model_not_found' } })

    const bad = handlePlaygroundMock(MODELS, { ...payload, messages: [] })
    expect(bad.status).toBe(400)
    expect(bad.body).toMatchObject({ error: { code: 'invalid_request' } })
  })
})
