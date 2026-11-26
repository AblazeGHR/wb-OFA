import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import PlaygroundPage from './PlaygroundPage'
import { ToastProvider } from '../ui/toast'
import { mockRequests, resetMock } from '../../lib/mock'
import { api } from '../../lib/api'

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <PlaygroundPage />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

async function waitModelLoaded() {
  const select = (await screen.findByTestId('playground-model')) as HTMLSelectElement
  await waitFor(() => expect(select.options.length).toBeGreaterThan(0))
}

async function sendMessage(text: string) {
  fireEvent.change(screen.getByTestId('playground-input'), { target: { value: text } })
  fireEvent.click(screen.getByTestId('playground-send'))
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('测试台 · 流式输出', () => {
  it('逐片显示回答，usage 与 credit 来自末帧', async () => {
    resetMock({ enabled: true, latencyMs: 0, playground: { chunkDelayMs: 0, chunks: 6 } })
    renderPage()
    await waitModelLoaded()

    await sendMessage('你好')

    await waitFor(
      () => expect(screen.getByTestId('playground-stream').textContent).toContain('mock 回答'),
      { timeout: 5_000 },
    )
    await waitFor(() =>
      expect(screen.getByTestId('playground-usage')).toHaveTextContent('credit 2'),
    )
    const usage = screen.getByTestId('playground-usage')
    expect(usage).not.toHaveTextContent('prompt 未提供')
    expect(usage).not.toHaveTextContent('completion 未提供')

    // 完成后消息区保留用户消息与助手回答
    await waitFor(() => expect(screen.getByTestId('playground-messages')).toHaveTextContent('你好'))
    expect(screen.getByTestId('playground-send')).toBeInTheDocument()
  })

  it('usage/credit 缺失时显示“未提供”', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      playground: { chunkDelayMs: 0, chunks: 2, includeUsage: false, includeCredit: false },
    })
    renderPage()
    await waitModelLoaded()

    await sendMessage('你好')

    await waitFor(() => expect(screen.getByTestId('playground-send')).toBeInTheDocument(), {
      timeout: 5_000,
    })
    expect(screen.getByTestId('playground-usage')).toHaveTextContent('prompt 未提供')
    expect(screen.getByTestId('playground-usage')).toHaveTextContent('total 未提供')
    expect(screen.getByTestId('playground-usage')).toHaveTextContent('credit 未提供')
  })

  it('错误帧展示原生错误信息与 code', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      playground: {
        chunkDelayMs: 0,
        chunks: 6,
        errorAfter: 2,
        errorMessage: '上游流中断，请重试',
        errorCode: 'upstream_stream_aborted',
      },
    })
    renderPage()
    await waitModelLoaded()

    await sendMessage('你好')

    await waitFor(
      () =>
        expect(screen.getByTestId('playground-error')).toHaveTextContent('上游流中断，请重试'),
      { timeout: 5_000 },
    )
    expect(screen.getByTestId('playground-error')).toHaveTextContent('upstream_stream_aborted')
  })

  it('可以中断生成，保留已收到的片段', async () => {
    resetMock({
      enabled: true,
      latencyMs: 0,
      playground: { chunkDelayMs: 20, chunks: 60, answer: 'y'.repeat(600) },
    })
    renderPage()
    await waitModelLoaded()

    await sendMessage('写长一点')

    // 等到真正收到分片（“等待首字…”占位也算非空，不能作为判据）
    await waitFor(
      () => expect((screen.getByTestId('playground-stream').textContent ?? '').length).toBeGreaterThan(10),
      { timeout: 5_000 },
    )
    fireEvent.click(screen.getByTestId('playground-stop'))

    await waitFor(() => expect(screen.getByText('已中断')).toBeInTheDocument())
    expect(screen.getByTestId('playground-stream').textContent?.length).toBeGreaterThan(0)
    expect(screen.queryByTestId('playground-error')).not.toBeInTheDocument()
    expect(screen.getByTestId('playground-send')).toBeInTheDocument()
  })
})

describe('测试台 · 多轮与参数', () => {
  it('第二轮请求携带历史消息与 temperature/max_tokens', async () => {
    resetMock({ enabled: true, latencyMs: 0, playground: { chunkDelayMs: 0, chunks: 2 } })
    renderPage()
    await waitModelLoaded()

    fireEvent.change(screen.getByTestId('playground-system'), {
      target: { value: '你是简洁的助手' },
    })
    fireEvent.change(screen.getByTestId('playground-temperature'), { target: { value: '0.5' } })
    fireEvent.change(screen.getByTestId('playground-max-tokens'), { target: { value: '128' } })

    await sendMessage('第一条')
    await waitFor(() => expect(screen.getByTestId('playground-send')).toBeInTheDocument(), {
      timeout: 5_000,
    })
    await waitFor(() => expect(screen.getByTestId('playground-messages')).toHaveTextContent('助手'))

    await sendMessage('第二条')
    await waitFor(() => expect(screen.getByTestId('playground-send')).toBeInTheDocument(), {
      timeout: 5_000,
    })

    const bodies = mockRequests()
      .filter((request) => request.path === '/api/playground/chat')
      .map((request) => request.body as { messages: Array<{ role: string; content: string }>; temperature?: number; max_tokens?: number; stream: boolean })
    expect(bodies).toHaveLength(2)
    const second = bodies[1]
    expect(second.stream).toBe(true)
    expect(second.temperature).toBe(0.5)
    expect(second.max_tokens).toBe(128)
    expect(second.messages[0]).toMatchObject({ role: 'system', content: '你是简洁的助手' })
    expect(second.messages.map((message) => message.role)).toEqual([
      'system',
      'user',
      'assistant',
      'user',
    ])
    expect(second.messages[3]).toMatchObject({ role: 'user', content: '第二条' })
  })

  it('参数非法时前端拦住', async () => {
    renderPage()
    await waitModelLoaded()

    fireEvent.change(screen.getByTestId('playground-input'), { target: { value: 'hi' } })
    fireEvent.change(screen.getByTestId('playground-temperature'), { target: { value: '3' } })
    fireEvent.click(screen.getByTestId('playground-send'))

    expect(await screen.findByTestId('playground-error')).toHaveTextContent(
      'temperature 需在 0-2 之间',
    )
  })

  it('没有可用模型时提示先选模型', async () => {
    resetMock({ enabled: true, latencyMs: 0, gatewayModels: [] })
    renderPage()
    await screen.findByTestId('playground-model')

    await sendMessage('hi')

    expect(await screen.findByTestId('playground-error')).toHaveTextContent('先选择模型')
  })
})

describe('测试台 · 模型加载态', () => {
  it('加载中显示 loading，而不是“没有可用模型”', async () => {
    vi.spyOn(api, 'listModels').mockReturnValue(new Promise(() => {}))
    renderPage()

    const select = await screen.findByTestId('playground-model')
    expect(select).toHaveTextContent('模型加载中')
    expect(select.textContent).not.toContain('没有可用模型')
  })
})
