import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { GatewaySettingsSection } from './GatewaySettingsSection'
import { ToastProvider } from '../../app/ui/toast'
import { ApiError, api } from '../../lib/api'
import { mockRequests, resetMock } from '../../lib/mock'

function renderSection() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <GatewaySettingsSection />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { queryClient }
}

beforeEach(() => {
  resetMock({ enabled: true, latencyMs: 0 })
})

describe('设置页 · 网关区', () => {
  it('加载别名与保留天数', async () => {
    renderSection()

    expect(await screen.findByTestId('alias-name-0')).toHaveValue('gpt-4o')
    expect(screen.getByTestId('alias-target-0')).toHaveValue('hunyuan-large')
    expect(screen.getByTestId('gateway-retention')).toHaveValue('90')
  })

  it('编辑别名后只提交 modelAliases', async () => {
    renderSection()
    await screen.findByTestId('alias-target-0')

    fireEvent.change(screen.getByTestId('alias-target-0'), {
      target: { value: 'hunyuan-turbo' },
    })
    fireEvent.click(screen.getByTestId('gateway-settings-save'))

    await waitFor(() => {
      const puts = mockRequests().filter(
        (request) => request.method === 'PUT' && request.path === '/api/gateway/settings',
      )
      expect(puts).toHaveLength(1)
      expect(puts[0].body).toEqual({ modelAliases: { 'gpt-4o': 'hunyuan-turbo' } })
    })
  })

  it('新增别名行并保存', async () => {
    renderSection()
    await screen.findByTestId('alias-name-0')

    fireEvent.click(screen.getByTestId('alias-add'))
    fireEvent.change(screen.getByTestId('alias-name-1'), { target: { value: 'claude' } })
    fireEvent.change(screen.getByTestId('alias-target-1'), { target: { value: 'hunyuan-large' } })
    fireEvent.click(screen.getByTestId('gateway-settings-save'))

    await waitFor(() => {
      const puts = mockRequests().filter(
        (request) => request.method === 'PUT' && request.path === '/api/gateway/settings',
      )
      expect(puts[0].body).toEqual({
        modelAliases: { 'gpt-4o': 'hunyuan-large', claude: 'hunyuan-large' },
      })
    })
  })

  it('保留天数越界时前端拦住', async () => {
    renderSection()
    await screen.findByTestId('gateway-retention')

    fireEvent.change(screen.getByTestId('gateway-retention'), { target: { value: '0' } })
    fireEvent.click(screen.getByTestId('gateway-settings-save'))

    expect(await screen.findByTestId('gateway-settings-problems')).toHaveTextContent(
      'logRetentionDays 必须在 1..365 之间',
    )
    expect(
      mockRequests().filter(
        (request) => request.method === 'PUT' && request.path === '/api/gateway/settings',
      ),
    ).toHaveLength(0)
  })

  it('后端 422 时按字段展示错误', async () => {
    vi.spyOn(api, 'updateGatewaySettings').mockRejectedValueOnce(
      new ApiError(422, 'invalid_request', 'logRetentionDays 非法：必须在 1..365 之间', {
        field: 'logRetentionDays',
      }),
    )
    renderSection()
    await screen.findByTestId('gateway-retention')

    fireEvent.change(screen.getByTestId('gateway-retention'), { target: { value: '30' } })
    fireEvent.click(screen.getByTestId('gateway-settings-save'))

    expect(await screen.findByTestId('gateway-settings-error')).toHaveTextContent(
      'logRetentionDays：logRetentionDays 非法',
    )
  })
})
