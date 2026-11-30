// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import type { CapabilityCandidate, CapabilityRoute } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { CapabilityRoutingSection } from './DataSources'

const request = vi.hoisted(() => ({ get: vi.fn(), patch: vi.fn() }))
vi.mock('@/lib/api', async importOriginal => {
  const original = await importOriginal<typeof import('@/lib/api')>()
  return { ...original, api: { ...original.api, capabilityMatrix: request.get, updateDataProviders: request.patch } }
})

afterEach(() => {
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

const sameSource: CapabilityCandidate = { name: 'free-source', display: '日 K 行情源', kind: 'plugin', available: true, status: 'ok' }

function route(id: string, field: CapabilityRoute['field'], effective: string, candidates: CapabilityCandidate[]): CapabilityRoute {
  return {
    id, field, label: id === 'daily' ? '日 K' : '除权', desc: '', default: 'tickflow', tf_tier: 'none',
    tf_available: true, usable: true, current: effective, current_display: effective, effective,
    effective_display: effective, candidates, pending: [],
  }
}

it.each([true, false])('copies only the adjustment route when the daily source supports it: %s', async eligible => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const capabilities = [
    route('daily', 'daily_data_provider', sameSource.name, [sameSource]),
    route('adj_factor', 'adj_factor_provider', 'tickflow', eligible ? [sameSource] : []),
  ]
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  queryClient.setQueryData(QK.capabilityMatrix, { capabilities })
  request.get.mockResolvedValue({ capabilities })
  request.patch.mockResolvedValue({ ok: true })
  const node = document.createElement('div')
  document.body.appendChild(node)
  const root = createRoot(node)
  try {
    await act(async () => root.render(<QueryClientProvider client={queryClient}><CapabilityRoutingSection /></QueryClientProvider>))
    const button = [...node.querySelectorAll('button')].find(element => element.textContent === '使用日 K 数据源')
    expect(button?.disabled).toBe(!eligible)
    await act(async () => button?.click())
    if (eligible) {
      expect(request.patch).toHaveBeenCalledTimes(1)
      expect(request.patch).toHaveBeenCalledWith({ adj_factor_provider: sameSource.name })
    } else {
      expect(request.patch).not.toHaveBeenCalled()
    }
  } finally {
    await act(async () => root.unmount())
    queryClient.clear()
    node.remove()
  }
})
