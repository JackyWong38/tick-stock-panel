// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { LimitForecast } from './Page'
import { limitForecastKeys } from './client'
import extension from './extension'

afterEach(() => vi.unstubAllGlobals())

it('registers a dedicated probability page in the sidebar', () => {
  expect(extension.routes?.[0]?.path).toBe('/limit-forecast')
  expect(extension.navigation?.[0]?.routeId).toBe(extension.routes?.[0]?.id)
})

it('renders a fixed live snapshot, reviewed outcomes, and weekly calibration', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  const live = { as_of: '2026-11-30T14:57:00+08:00', feature_date: '2026-11-30', target_date: '2026-12-01', model_version: 'v1', covered: 8, universe: 10, rows: [{ symbol: '600000.SH', name: '浦发银行', probability: 0.52, samples: 120 }], requested: [], state: 'ready' as const }
  const review = { dates: ['2026-11-28'], date: '2026-11-28', feature_date: '2026-11-28', rows: [
      { symbol: '600000.SH', name: '浦发银行', probability: 0.6, outcome: 'hit' },
      { symbol: '000001.SZ', name: '平安银行', probability: 0.5, outcome: 'missed' },
      { symbol: '600519.SH', name: '贵州茅台', probability: 0.3, outcome: 'false_positive' },
    ], weekly: { week: '2026-W48', brier: 0.12, baseline_brier: 0.2, adopted: true, samples: 48, report: '本周校准优于基线。' } }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(limitForecastKeys.live(), live)
  client.setQueryData(limitForecastKeys.review(), review)
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  try {
    await act(async () => root.render(<QueryClientProvider client={client}><LimitForecast /></QueryClientProvider>))
    await vi.waitFor(() => expect(host.textContent).toContain('预测后未涨停'))
    expect(host.textContent).toContain('下一交易日收盘涨停')
    expect(host.textContent).toContain('80.0%')
    expect(host.textContent).toContain('52.0%')
    expect(host.textContent).toContain('漏掉涨停')
    expect(host.textContent).toContain('本周校准优于基线。')
  } finally {
    await act(async () => root.unmount())
    client.clear()
    host.remove()
  }
})
