import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mockAccounts, mockRequests, resetMock } from '../../lib/mock'
import { ToastProvider } from '../../app/ui/toast'
import { ExportAccountsDialog, ImportAccountsDialog } from './AccountTransferDialogs'

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
  vi.restoreAllMocks()
})

describe('导出凭据弹窗', () => {
  it('必须勾选确认后下载全部账号 JSON，请求带 includeSecrets+confirm', async () => {
    Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    render(
      <ToastProvider>
        <ExportAccountsDialog open onClose={vi.fn()} />
      </ToastProvider>,
    )
    const confirm = screen.getByTestId('export-confirm')
    expect(confirm).toBeDisabled()
    fireEvent.click(screen.getByTestId('export-confirm-check'))
    fireEvent.click(confirm)
    await waitFor(() => expect(clickSpy).toHaveBeenCalled())
    expect(
      mockRequests().some((r) =>
        r.path.startsWith('/api/accounts/export?includeSecrets=true&confirm=true'),
      ),
    ).toBe(true)
  })

  it('单账号导出带 accountId', async () => {
    Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const account = mockAccounts()[0]
    render(
      <ToastProvider>
        <ExportAccountsDialog open account={account} onClose={vi.fn()} />
      </ToastProvider>,
    )
    fireEvent.click(screen.getByTestId('export-confirm-check'))
    fireEvent.click(screen.getByTestId('export-confirm'))
    await waitFor(() => expect(HTMLAnchorElement.prototype.click).toHaveBeenCalled())
    expect(
      mockRequests().some((r) => r.path.includes(`accountId=${account.id}`)),
    ).toBe(true)
  })
})

describe('导入弹窗', () => {
  const exported = {
    accounts: [
      {
        variant: 'cn',
        uid: 'u-new-11111111',
        nickname: '新账号',
        tokenExpiresAt: null,
        secrets: { access_token: 'tok-new-123456789', refresh_token: 'rt-new-123456789', uid: 'u-new-11111111' },
      },
    ],
  }

  it('文件导入先 dry-run 再 apply，并支持覆盖选项', async () => {
    const onImported = vi.fn()
    render(
      <ToastProvider>
        <ImportAccountsDialog open onClose={vi.fn()} onImported={onImported} />
      </ToastProvider>,
    )
    fireEvent.change(screen.getByTestId('import-json-text'), {
      target: { value: JSON.stringify(exported) },
    })
    fireEvent.click(screen.getByTestId('import-precheck'))
    await waitFor(() => expect(screen.getByTestId('import-preview')).toHaveTextContent('新增 1'))
    fireEvent.click(screen.getByTestId('import-overwrite'))
    fireEvent.click(screen.getByTestId('import-apply'))
    await waitFor(() => expect(onImported).toHaveBeenCalled())
    const imports = mockRequests().filter((r) => r.path === '/api/accounts/import')
    expect(imports.length).toBe(2)
    expect(imports[0].method).toBe('POST')
    expect(imports[1].method).toBe('POST')
  })

  it('非法 JSON 显示错误', async () => {
    render(
      <ToastProvider>
        <ImportAccountsDialog open onClose={vi.fn()} onImported={vi.fn()} />
      </ToastProvider>,
    )
    fireEvent.change(screen.getByTestId('import-json-text'), { target: { value: '{bad' } })
    fireEvent.click(screen.getByTestId('import-precheck'))
    expect(await screen.findByTestId('import-error')).toHaveTextContent('不是合法的 JSON')
  })

  it('官方 Token 提交成功后刷新账号，过期 token 显示错误', async () => {
    const onImported = vi.fn()
    render(
      <ToastProvider>
        <ImportAccountsDialog open onClose={vi.fn()} onImported={onImported} />
      </ToastProvider>,
    )
    fireEvent.click(screen.getByTestId('import-tab-token'))
    fireEvent.change(screen.getByTestId('token-account-input'), {
      target: { value: 'aaa.bbb.ccc-token-value' },
    })
    fireEvent.click(screen.getByTestId('token-account-submit'))
    await waitFor(() => expect(onImported).toHaveBeenCalled())
    expect(mockRequests().some((r) => r.path === '/api/accounts/token')).toBe(true)

    onImported.mockClear()
    fireEvent.click(screen.getByTestId('import-tab-token'))
    fireEvent.change(screen.getByTestId('token-account-input'), {
      target: { value: 'this-token-is-expired-now' },
    })
    fireEvent.click(screen.getByTestId('token-account-submit'))
    expect(await screen.findByTestId('import-error')).toHaveTextContent('已过期')
  })
})
