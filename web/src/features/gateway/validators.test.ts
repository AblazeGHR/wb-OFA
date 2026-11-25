import { describe, expect, it } from 'vitest'
import {
  EMPTY_KEY_DRAFT,
  aliasRowsFrom,
  buildKeyPayload,
  parseExpires,
  parseIpLines,
  parseRetention,
  validateAliasRows,
  type AliasRow,
} from './validators'

function draft(patch: Partial<typeof EMPTY_KEY_DRAFT> = {}) {
  return { ...EMPTY_KEY_DRAFT, ...patch }
}

describe('buildKeyPayload', () => {
  it('最小表单只带 name，其余保持 null/空数组', () => {
    const result = buildKeyPayload(draft({ name: '  本地开发  ' }))
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(result.payload).toEqual({
      name: '本地开发',
      variantLimit: null,
      expiresAt: null,
      maxIps: null,
      tokenQuota: null,
      ipAllowlist: [],
      modelAllowlist: [],
    })
  })

  it('完整表单解析配额/白名单/版本', () => {
    const result = buildKeyPayload(
      draft({
        name: 'ci',
        variantLimit: 'cn',
        tokenQuota: '100000',
        maxIps: '10',
        ipAllowlist: '127.0.0.1\n192.168.1.0/24\n127.0.0.1',
        modelAllowlist: 'hunyuan-large\n',
      }),
    )
    expect(result.ok).toBe(true)
    if (!result.ok) return
    expect(result.payload.variantLimit).toBe('cn')
    expect(result.payload.tokenQuota).toBe(100_000)
    expect(result.payload.maxIps).toBe(10)
    expect(result.payload.ipAllowlist).toEqual(['127.0.0.1', '192.168.1.0/24'])
    expect(result.payload.modelAllowlist).toEqual(['hunyuan-large'])
  })

  it('一次给全问题：name 必填、配额越界、IP 非法', () => {
    const result = buildKeyPayload(
      draft({ name: ' ', tokenQuota: '0', ipAllowlist: 'not-an-ip' }),
    )
    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.problems.join('\n')).toContain('name 必填')
    expect(result.problems.join('\n')).toContain('tokenQuota 必须在 1..1000000000 之间')
    expect(result.problems.join('\n')).toContain('ipAllowlist 第 1 行不是合法的 IP 或 CIDR')
  })

  it('maxIps 超上限与非法数字都算问题', () => {
    const result = buildKeyPayload(draft({ name: 'x', maxIps: '1001' }))
    expect(result).toMatchObject({ ok: false })
    const bad = buildKeyPayload(draft({ name: 'x', maxIps: '1.5' }))
    expect(bad.ok).toBe(false)
  })
})

describe('parseExpires', () => {
  it('空值表示永久', () => {
    expect(parseExpires('')).toEqual({ ok: true, value: null })
  })

  it('必须是未来时间', () => {
    expect(parseExpires('2020-01-01T00:00')).toMatchObject({
      ok: false,
      problem: 'expiresAt 必须是未来时间',
    })
  })

  it('合法时间转成 ISO', () => {
    const future = new Date(Date.now() + 86_400_000)
    const result = parseExpires(future.toISOString())
    expect(result.ok).toBe(true)
    if (!result.ok || !result.value) return
    expect(Date.parse(result.value)).toBeGreaterThan(Date.now())
  })
})

describe('parseIpLines / parseRetention', () => {
  it('接受 IPv4、CIDR 与 IPv6', () => {
    expect(parseIpLines('10.0.0.5\n10.0.0.0/24\n::1')).toMatchObject({ ok: true })
  })

  it('保留天数必须在范围内', () => {
    expect(parseRetention('90')).toEqual({ ok: true, value: 90 })
    expect(parseRetention('0')).toMatchObject({ ok: false, problem: 'logRetentionDays 必须在 1..365 之间' })
    expect(parseRetention('abc')).toMatchObject({ ok: false })
  })
})

describe('validateAliasRows', () => {
  const rows: AliasRow[] = [
    { key: 'a', alias: 'gpt-4o', target: 'hunyuan-large' },
    { key: 'b', alias: 'claude', target: 'hunyuan-turbo' },
  ]

  it('正常别名转成对象', () => {
    expect(validateAliasRows(rows)).toEqual({
      ok: true,
      aliases: { 'gpt-4o': 'hunyuan-large', claude: 'hunyuan-turbo' },
    })
  })

  it('空别名、空目标与重复都报问题', () => {
    const result = validateAliasRows([
      { key: 'a', alias: ' ', target: 'x' },
      { key: 'b', alias: 'k', target: ' ' },
      { key: 'c', alias: 'k', target: 'y' },
      { key: 'd', alias: 'k', target: 'z' },
    ])
    expect(result.ok).toBe(false)
    if (result.ok) return
    expect(result.problems.join('\n')).toContain('第 1 行别名不能为空')
    expect(result.problems.join('\n')).toContain('别名 k 的目标模型不能为空')
    expect(result.problems.join('\n')).toContain('别名 k 重复')
  })

  it('aliasRowsFrom 保留映射顺序', () => {
    const converted = aliasRowsFrom({ a: 'x', b: 'y' })
    expect(converted.map((row) => [row.alias, row.target])).toEqual([
      ['a', 'x'],
      ['b', 'y'],
    ])
  })
})
