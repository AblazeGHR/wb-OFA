import { useEffect, useRef, useState } from 'react'
import { describeError, isUnauthorized } from '../../lib/api'
import { isMockEnabled } from '../../lib/mock'
import { cn } from '../../lib/cn'
import type { ChatMessage, PlaygroundChatRequest } from '../../lib/types'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { IconAlert, IconPlay, IconSpinner, IconTrash } from '../ui/icons'
import { useModels } from '../../features/models/queries'
import { AdminTokenPrompt } from '../../features/system/AdminTokenPrompt'
import { initialStream, reduceSse, type StreamSnapshot } from '../../features/playground/sse'
import { streamPlaygroundChat } from '../../features/playground/client'

const FIELD_CLASSES =
  'rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-sm text-slate-900 ' +
  'placeholder:text-slate-400 focus:border-indigo-400 focus:outline-none ' +
  'dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder:text-slate-500 ' +
  'aria-[invalid=true]:border-rose-400'

function roleLabel(role: ChatMessage['role']): string {
  if (role === 'system') return '系统'
  if (role === 'assistant') return '助手'
  return '我'
}

/** 测试台：管理员本地调试，流式透传 /api/playground/chat；不建 key、不计配额。 */
export default function PlaygroundPage() {
  const modelsQuery = useModels()
  const models = modelsQuery.data?.models ?? []

  const [model, setModel] = useState('')
  const [systemPrompt, setSystemPrompt] = useState('')
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState('')
  const [temperature, setTemperature] = useState('')
  const [maxTokens, setMaxTokens] = useState('')
  const [snapshot, setSnapshot] = useState<StreamSnapshot>(() => initialStream())
  const [streaming, setStreaming] = useState(false)
  const [interrupted, setInterrupted] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const [unauthorized, setUnauthorized] = useState(false)

  const snapshotRef = useRef<StreamSnapshot>(initialStream())
  const controllerRef = useRef<AbortController | null>(null)

  useEffect(() => {
    if (!model && models.length > 0) setModel(models[0].id)
  }, [models, model])

  const resetStream = () => {
    snapshotRef.current = initialStream()
    setSnapshot(snapshotRef.current)
    setInterrupted(false)
    setProblem(null)
    setUnauthorized(false)
  }

  const stop = () => {
    controllerRef.current?.abort()
  }

  const clear = () => {
    stop()
    setMessages([])
    resetStream()
  }

  const send = async () => {
    if (streaming) return
    const text = input.trim()
    if (!text) {
      setProblem('请输入消息内容')
      return
    }
    if (!model) {
      setProblem('先选择模型')
      return
    }
    let temp: number | undefined
    if (temperature.trim()) {
      const value = Number(temperature)
      if (!Number.isFinite(value) || value < 0 || value > 2) {
        setProblem('temperature 需在 0-2 之间')
        return
      }
      temp = value
    }
    let maxTokensValue: number | undefined
    if (maxTokens.trim()) {
      const value = Number(maxTokens)
      if (!Number.isInteger(value) || value <= 0) {
        setProblem('max tokens 必须是正整数')
        return
      }
      maxTokensValue = value
    }

    const history: ChatMessage[] = [
      ...(systemPrompt.trim() ? [{ role: 'system' as const, content: systemPrompt.trim() }] : []),
      ...messages,
      { role: 'user' as const, content: text },
    ]
    const payload: PlaygroundChatRequest = {
      model,
      messages: history,
      stream: true,
      ...(temp !== undefined ? { temperature: temp } : {}),
      ...(maxTokensValue !== undefined ? { max_tokens: maxTokensValue } : {}),
    }

    setMessages((previous) => [...previous, { role: 'user', content: text }])
    setInput('')
    resetStream()
    setStreaming(true)
    const controller = new AbortController()
    controllerRef.current = controller

    try {
      await streamPlaygroundChat(payload, {
        signal: controller.signal,
        onEvent: (data) => {
          snapshotRef.current = reduceSse(snapshotRef.current, data)
          setSnapshot(snapshotRef.current)
        },
      })
      const final = snapshotRef.current
      if (!final.error && final.text) {
        setMessages((previous) => [...previous, { role: 'assistant', content: final.text }])
      }
      if (final.error) setProblem(`${final.error.message}${final.error.code ? `（${final.error.code}）` : ''}`)
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') {
        setInterrupted(true)
        const partial = snapshotRef.current
        if (partial.text) {
          setMessages((previous) => [...previous, { role: 'assistant', content: partial.text }])
        }
      } else {
        setProblem(describeError(error))
        setUnauthorized(isUnauthorized(error))
      }
    } finally {
      setStreaming(false)
      controllerRef.current = null
    }
  }

  const usage = snapshot.usage
  const credit = snapshot.credit

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-slate-100">测试台</h1>
            <Badge tone="info">仅管理员本地可用</Badge>
            {isMockEnabled() ? <Badge tone="warning">MOCK</Badge> : null}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            与 <code>/v1/chat/completions</code> 同 body；不建 key、不计配额，流式逐片透传。
          </p>
        </div>
        <Button variant="secondary" onClick={clear} disabled={streaming} data-testid="playground-clear">
          <IconTrash />
          清空会话
        </Button>
      </div>

      {modelsQuery.isError ? (
        <div
          role="alert"
          className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2">
              <IconAlert className="h-4 w-4 shrink-0" />
              无法加载模型：{describeError(modelsQuery.error)}
            </span>
            <Button size="sm" variant="secondary" onClick={() => void modelsQuery.refetch()}>
              重试
            </Button>
          </div>
        </div>
      ) : null}

      <div className="grid gap-2 sm:grid-cols-[minmax(180px,1.5fr)_120px_140px]">
        <label className="text-xs text-slate-500 dark:text-slate-400">
          模型
          <select
            value={model}
            onChange={(event) => setModel(event.target.value)}
            aria-label="选择模型"
            data-testid="playground-model"
            className={`mt-1 block w-full ${FIELD_CLASSES}`}
          >
            {modelsQuery.isPending ? (
              <option value="">模型加载中…</option>
            ) : models.length === 0 ? (
              <option value="">（没有可用模型）</option>
            ) : null}
            {models.map((item) => (
              <option key={item.id} value={item.id}>
                {item.id}
                {item.displayName && item.displayName !== item.id ? ` · ${item.displayName}` : ''}
              </option>
            ))}
          </select>
        </label>

        <label className="text-xs text-slate-500 dark:text-slate-400">
          temperature
          <input
            value={temperature}
            onChange={(event) => setTemperature(event.target.value)}
            placeholder="可选 0-2"
            inputMode="decimal"
            aria-label="temperature"
            data-testid="playground-temperature"
            className={`mt-1 block w-full ${FIELD_CLASSES}`}
          />
        </label>

        <label className="text-xs text-slate-500 dark:text-slate-400">
          max tokens
          <input
            value={maxTokens}
            onChange={(event) => setMaxTokens(event.target.value)}
            placeholder="可选正整数"
            inputMode="numeric"
            aria-label="max tokens"
            data-testid="playground-max-tokens"
            className={`mt-1 block w-full ${FIELD_CLASSES}`}
          />
        </label>
      </div>

      <label className="block text-xs text-slate-500 dark:text-slate-400">
        system 提示词（可选）
        <textarea
          value={systemPrompt}
          onChange={(event) => setSystemPrompt(event.target.value)}
          rows={2}
          placeholder="例如：你是一个简洁的中文助手。"
          aria-label="system 提示词"
          data-testid="playground-system"
          className={`mt-1 block w-full ${FIELD_CLASSES}`}
        />
      </label>

      <section
        data-testid="playground-messages"
        className="min-h-[12rem] space-y-2 rounded-2xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900"
      >
        {messages.length === 0 && !streaming && !snapshot.text ? (
          <p className="py-10 text-center text-xs text-slate-400 dark:text-slate-500">
            还没有消息：输入内容后点“发送”，流式输出会逐片显示。
          </p>
        ) : null}

        {messages.map((message, index) => (
          <div
            key={`${message.role}-${index}`}
            className={cn(
              'rounded-xl px-3 py-2 text-sm',
              message.role === 'user'
                ? 'bg-indigo-50 text-slate-800 dark:bg-indigo-500/10 dark:text-slate-100'
                : 'bg-slate-50 text-slate-700 dark:bg-slate-800/60 dark:text-slate-200',
            )}
          >
            <div className="mb-1 text-[11px] text-slate-400 dark:text-slate-500">{roleLabel(message.role)}</div>
            <p className="whitespace-pre-wrap break-words">{message.content}</p>
          </div>
        ))}

        {streaming || snapshot.text || interrupted ? (
          <div className="rounded-xl bg-slate-50 px-3 py-2 text-sm text-slate-700 dark:bg-slate-800/60 dark:text-slate-200">
            <div className="mb-1 flex items-center gap-2 text-[11px] text-slate-400 dark:text-slate-500">
              <span>助手</span>
              {streaming ? <span className="inline-flex items-center gap-1"><IconSpinner className="h-3 w-3" />生成中</span> : null}
              {interrupted ? <Badge tone="warning">已中断</Badge> : null}
            </div>
            <p className="whitespace-pre-wrap break-words" data-testid="playground-stream">
              {snapshot.text || (streaming ? '等待首字…' : '') || (interrupted ? '（已中断，未收到内容）' : '')}
            </p>
          </div>
        ) : null}
      </section>

      <div className="flex items-end gap-2">
        <label className="min-w-0 flex-1 text-xs text-slate-500 dark:text-slate-400">
          消息
          <textarea
            value={input}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault()
                void send()
              }
            }}
            rows={2}
            placeholder="Enter 发送，Shift+Enter 换行"
            aria-label="消息内容"
            data-testid="playground-input"
            className={`mt-1 block w-full ${FIELD_CLASSES}`}
          />
        </label>
        {streaming ? (
          <Button variant="danger" onClick={stop} data-testid="playground-stop">
            停止
          </Button>
        ) : (
          <Button variant="primary" onClick={() => void send()} data-testid="playground-send">
            <IconPlay />
            发送
          </Button>
        )}
      </div>

      {problem ? (
        <div
          role="alert"
          data-testid="playground-error"
          className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
        >
          <div className="flex items-start gap-2">
            <IconAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{problem}</span>
          </div>
          {unauthorized ? <AdminTokenPrompt onRetried={() => setProblem(null)} /> : null}
        </div>
      ) : null}

      <section
        data-testid="playground-usage"
        className="rounded-2xl border border-slate-200 bg-white px-4 py-3 text-xs dark:border-slate-800 dark:bg-slate-900"
      >
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
          <span className="text-slate-500 dark:text-slate-400">usage</span>
          <span className="tabular-nums text-slate-700 dark:text-slate-200">
            prompt {usage ? usage.promptTokens : '未提供'}
          </span>
          <span className="tabular-nums text-slate-700 dark:text-slate-200">
            completion {usage ? usage.completionTokens : '未提供'}
          </span>
          <span className="tabular-nums text-slate-700 dark:text-slate-200">
            total {usage ? usage.totalTokens : '未提供'}
          </span>
          <span className="ml-auto tabular-nums text-slate-700 dark:text-slate-200">
            credit {credit === null ? '未提供' : credit}
          </span>
        </div>
        <p className="mt-1 text-[11px] text-slate-400 dark:text-slate-500">
          上游未给 usage/credit 时显示“未提供”，不按 0 记；流式 usage 来自末帧。
        </p>
      </section>
    </div>
  )
}
