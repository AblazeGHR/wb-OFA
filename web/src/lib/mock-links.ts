/** `/api/session-links` 的 mock：列表 / 删除 / 逐副本同步（含冲突与覆盖）。 */
import type { LinkSyncCopyResult, LinkSyncResponse, SessionLink } from './types'

export interface LinksMockOptions {
  links?: SessionLink[]
  /** 强制每个副本都冲突（用于覆盖重试的测试）。 */
  forceConflict?: boolean
}

export interface LinksMockState {
  links: SessionLink[]
  forceConflict: boolean
  seq: number
}

export interface LinksMockResult {
  status: number
  body: unknown
}

function iso(): string {
  return new Date().toISOString()
}

function errorBody(code: string, message: string) {
  return { error: { code, message, details: {} } }
}

function defaultLinks(): SessionLink[] {
  return [
    {
      id: 'link_mock_01',
      client: 'workbuddy',
      sourceAccountId: 'acc_mock_cn_01',
      sourceSessionId: 's-workbuddy-01',
      title: '重构登录流程',
      baselineHash: 'hash-a',
      createdAt: iso(),
      updatedAt: iso(),
      copies: [
        {
          accountId: 'acc_mock_ai_01',
          sessionId: 's-workbuddy-01-copy-mock',
          baselineHash: 'hash-a',
          status: 'appended',
          updatedAt: iso(),
        },
        {
          accountId: 'acc_mock_cn_02',
          sessionId: 's-workbuddy-01-copy2',
          baselineHash: 'hash-old',
          status: 'conflict',
          updatedAt: iso(),
        },
      ],
    },
    {
      id: 'link_mock_02',
      client: 'ide',
      sourceAccountId: 'acc_mock_ai_01',
      sourceSessionId: 's-ide-01',
      title: 'IDE 会话样例',
      baselineHash: 'hash-b',
      createdAt: iso(),
      updatedAt: iso(),
      copies: [
        {
          accountId: 'acc_mock_cn_01',
          sessionId: 's-ide-01-copy-mock',
          baselineHash: 'hash-b',
          status: 'pending',
          updatedAt: iso(),
        },
      ],
    },
  ]
}

export function createLinksMockState(options: LinksMockOptions = {}): LinksMockState {
  return {
    links: structuredClone(options.links ?? defaultLinks()),
    forceConflict: options.forceConflict ?? false,
    seq: 0,
  }
}

const SYNCABLE = /^\/api\/session-links\/([^/]+)\/sync$/
const ITEM = /^\/api\/session-links\/([^/]+)$/

export function handleLinksMock(
  state: LinksMockState,
  request: { method: string; path: string; body?: unknown },
): LinksMockResult | null {
  const url = new URL(request.path, 'http://mock.local')
  const path = url.pathname
  const method = request.method.toUpperCase()

  if (path === '/api/session-links' && method === 'GET') {
    const client = url.searchParams.get('client') ?? ''
    const links = client ? state.links.filter((link) => link.client === client) : state.links
    return { status: 200, body: { links: structuredClone(links) } }
  }

  const syncMatch = SYNCABLE.exec(path)
  if (syncMatch && method === 'POST') {
    const id = decodeURIComponent(syncMatch[1])
    const link = state.links.find((item) => item.id === id)
    if (!link) return { status: 404, body: errorBody('link_not_found', '会话关联不存在') }

    const payload = (request.body ?? {}) as { overwrite?: boolean; targetAccountId?: string }
    const overwrite = payload.overwrite === true
    const target = payload.targetAccountId

    const results: LinkSyncCopyResult[] = link.copies
      .filter((copy) => !target || copy.accountId === target)
      .map((copy) => {
        const conflicting = state.forceConflict || copy.status === 'conflict'
        if (conflicting && !overwrite) {
          return {
            accountId: copy.accountId,
            sessionId: copy.sessionId,
            status: 'conflict',
            appended: 0,
            overwritten: false,
            conflict: { reason: 'baseline_changed', baselineHash: copy.baselineHash },
            newBaselineHash: null,
          }
        }
        state.seq += 1
        const newBaseline = `hash-${state.seq}-${Date.now().toString(36)}`
        const overwritten = conflicting && overwrite
        const appended = overwritten ? 0 : 5
        copy.status = overwritten ? 'overwritten' : 'appended'
        copy.baselineHash = newBaseline
        copy.updatedAt = iso()
        link.updatedAt = iso()
        return {
          accountId: copy.accountId,
          sessionId: copy.sessionId,
          status: copy.status,
          appended,
          overwritten,
          conflict: null,
          newBaselineHash: newBaseline,
        }
      })

    if (results.length === 0) {
      return { status: 404, body: errorBody('account_not_found', '目标账号不在此关联组里') }
    }

    const body: LinkSyncResponse = {
      linkId: link.id,
      ok: results.every((item) => item.status !== 'conflict' && item.status !== 'error'),
      failed: results.filter((item) => item.status === 'error').length,
      results,
    }
    return { status: 200, body }
  }

  const itemMatch = ITEM.exec(path)
  if (itemMatch && method === 'DELETE') {
    const id = decodeURIComponent(itemMatch[1])
    const exists = state.links.some((link) => link.id === id)
    if (!exists) return { status: 404, body: errorBody('link_not_found', '会话关联不存在') }
    state.links = state.links.filter((link) => link.id !== id)
    return { status: 200, body: { deleted: true, id } }
  }

  return null
}
