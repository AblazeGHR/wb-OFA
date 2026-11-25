import { describe, expect, it } from 'vitest'
import type { Job } from '../../lib/types'
import { COPY_STATUS_LABEL, copyStatusTone, readCopyResult } from './presentation'

function copyJob(result: Record<string, unknown>): Job {
  return {
    id: 'job_copy',
    type: 'session.copy',
    status: 'done',
    progress: 100,
    total: 100,
    message: '完成',
    result,
    error: null,
    createdAt: '2026-11-26T00:00:00+08:00',
    updatedAt: '2026-11-26T00:00:01+08:00',
  }
}

const SERVER_SHAPED = copyJob({
  client: 'workbuddy',
  fromAccountId: 'acc_src',
  toAccountId: 'acc_dst',
  sessionIds: ['s1', 's2'],
  linkSuggestion: {
    client: 'workbuddy',
    sourceAccountId: 'acc_src',
    copies: [{ accountId: 'acc_dst', sessionId: 's1-copy' }],
  },
  sidecar: {
    status: 'done',
    result: {
      copies: [
        { sourceId: 's1', newId: 's1-copy', status: 'copied', workspace: 'proj-a' },
        { sourceId: 's2', newId: 's2-copy', status: 'already', workspace: 'proj-b' },
      ],
      copiedCount: 2,
      errorCount: 0,
      linkSuggestion: {
        client: 'workbuddy',
        sourceAccountId: 'acc_src',
        copies: [{ accountId: 'acc_dst', sessionId: 's1-copy' }],
      },
    },
  },
})

describe('readCopyResult', () => {
  it('从主服务的 result.sidecar.result 里取出逐条结果与 linkSuggestion', () => {
    const view = readCopyResult(SERVER_SHAPED)
    expect(view?.copies).toHaveLength(2)
    expect(view?.copiedCount).toBe(2)
    expect(view?.errorCount).toBe(0)
    expect(view?.linkSuggestion?.copies[0].sessionId).toBe('s1-copy')
  })

  it('缺 sidecar 包装但顶层有 linkSuggestion 时也能展示建议', () => {
    const view = readCopyResult(
      copyJob({
        linkSuggestion: { client: 'ide', sourceAccountId: 'acc_src', copies: [] },
      }),
    )
    expect(view?.copies).toEqual([])
    expect(view?.linkSuggestion?.client).toBe('ide')
  })

  it('统计缺失时按状态兜底计算', () => {
    const view = readCopyResult(
      copyJob({
        sidecar: {
          result: {
            copies: [
              { sourceId: 'a', newId: 'a2', status: 'copied' },
              { sourceId: 'b', newId: '', status: 'error', error: { message: '坏索引' } },
            ],
          },
        },
      }),
    )
    expect(view?.copiedCount).toBe(1)
    expect(view?.errorCount).toBe(1)
  })

  it('没有任务或结果为空时返回 null', () => {
    expect(readCopyResult(null)).toBeNull()
    expect(readCopyResult(copyJob({}))).toBeNull()
  })
})

describe('会话复制状态展示', () => {
  it('三种状态有中文标签与不同 tone', () => {
    expect(COPY_STATUS_LABEL.copied).toBe('已复制')
    expect(COPY_STATUS_LABEL.already).toBe('已存在')
    expect(COPY_STATUS_LABEL.error).toBe('失败')
    expect(copyStatusTone('copied')).toBe('success')
    expect(copyStatusTone('already')).toBe('info')
    expect(copyStatusTone('error')).toBe('danger')
  })
})
