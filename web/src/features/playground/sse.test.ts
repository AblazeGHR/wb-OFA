import { describe, expect, it } from 'vitest'
import { initialStream, nativeErrorMessage, reduceSse, splitSseFrames } from './sse'

describe('reduceSse', () => {
  it('累加 delta 内容并保留 usage/credit', () => {
    let state = initialStream()
    state = reduceSse(state, JSON.stringify({ choices: [{ delta: { role: 'assistant', content: '' } }] }))
    state = reduceSse(state, JSON.stringify({ choices: [{ delta: { content: '你' } }] }))
    state = reduceSse(state, JSON.stringify({ choices: [{ delta: { content: '好' } }] }))
    expect(state.text).toBe('你好')

    state = reduceSse(
      state,
      JSON.stringify({
        choices: [],
        usage: { prompt_tokens: 12, completion_tokens: 3, total_tokens: 15, credit: 2 },
      }),
    )
    expect(state.usage).toEqual({
      promptTokens: 12,
      completionTokens: 3,
      totalTokens: 15,
      credit: 2,
    })
    expect(state.credit).toBe(2)
  })

  it('credit 也可来自顶层 credit/credits', () => {
    const state = reduceSse(initialStream(), JSON.stringify({ credit: 1.5 }))
    expect(state.credit).toBe(1.5)
  })

  it('缺失 usage/credit 时保持 null（不按 0 记）', () => {
    let state = reduceSse(initialStream(), JSON.stringify({ choices: [{ delta: { content: 'x' } }] }))
    state = reduceSse(state, JSON.stringify({ usage: { prompt_tokens: 5, completion_tokens: 1 } }))
    expect(state.usage).toMatchObject({ promptTokens: 5, completionTokens: 1, totalTokens: 6 })
    expect(state.credit).toBeNull()
  })

  it('非流式 message.content 也能累加', () => {
    const state = reduceSse(
      initialStream(),
      JSON.stringify({ choices: [{ message: { role: 'assistant', content: '整段回答' } }] }),
    )
    expect(state.text).toBe('整段回答')
  })

  it('错误帧转成 message/code，[DONE] 标记结束', () => {
    let state = reduceSse(initialStream(), JSON.stringify({ choices: [{ delta: { content: '半' } }] }))
    state = reduceSse(
      state,
      JSON.stringify({ error: { message: '上游流中断', type: 'api_error', code: 'stream_aborted' } }),
    )
    expect(state.error).toEqual({ message: '上游流中断', code: 'stream_aborted' })
    expect(state.text).toBe('半')

    state = reduceSse(state, '[DONE]')
    expect(state.done).toBe(true)
  })

  it('忽略非 JSON 与空负载', () => {
    const state = initialStream()
    expect(reduceSse(state, 'not-json')).toBe(state)
    expect(reduceSse(state, '   ')).toBe(state)
  })
})

describe('splitSseFrames', () => {
  it('按空行分帧并保留不完整尾巴', () => {
    const { events, rest } = splitSseFrames('data: a\n\ndata: b\n\ndata: partial')
    expect(events).toEqual(['a', 'b'])
    expect(rest).toBe('data: partial')
  })

  it('多行 data 合并，忽略注释行', () => {
    const { events } = splitSseFrames(': keepalive\ndata: line1\ndata: line2\n\n')
    expect(events).toEqual(['line1\nline2'])
  })
})

describe('nativeErrorMessage', () => {
  it('解析协议原生错误体', () => {
    expect(
      nativeErrorMessage({ error: { message: '模型不存在', type: 'invalid_request_error', code: 'model_not_found' } }),
    ).toEqual({ message: '模型不存在', code: 'model_not_found' })
  })

  it('非错误体返回 null', () => {
    expect(nativeErrorMessage({ ok: true })).toBeNull()
    expect(nativeErrorMessage(null)).toBeNull()
  })
})
