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
  const live = { as_of: '2026-11-30T14:57:00+08:00', feature_date: '2026-11-30', target_date: '2026-12-01', model_version: 'cohort-v2/test', covered: 8, universe: 10, rows: [{ symbol: '600000.SH', name: '浦发银行', probability: 0.52, samples: 120, reasons: ['当日封板/炸板宽度处于偏强分组', '历史同类样本 120 条；收缩后估计'] }], requested: [], state: 'ready' as const }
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
    expect(host.textContent).toContain('超过 20.0%')
    expect(host.textContent).toContain('当日封板/炸板宽度处于偏强分组')
    expect(host.textContent).toContain('历史同类样本 120 条；收缩后估计')
    expect(host.textContent).toContain('65 个已完成交易日')
    expect(host.textContent).toContain('漏掉涨停')
    expect(host.textContent).toContain('本周校准优于基线。')
  } finally {
    await act(async () => root.unmount())
    client.clear()
    host.remove()
  }
})

it('shows all qualifying rows through pagination', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  const rows = Array.from({ length: 26 }, (_, index) => ({
    symbol: `600${String(index).padStart(3, '0')}.SH`, name: `股票${index + 1}`, probability: 0.21 + index / 100, samples: 65, reasons: [`证据 ${index + 1}`],
  }))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(limitForecastKeys.live(), { as_of: null, feature_date: '2026-11-30', target_date: '2026-12-01', model_version: 'v1', covered: 26, universe: 26, rows, requested: [], state: 'ready' })
  client.setQueryData(limitForecastKeys.review(), { dates: [], date: null, feature_date: null, rows: [], weekly: null })
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  try {
    await act(async () => root.render(<QueryClientProvider client={client}><LimitForecast /></QueryClientProvider>))
    expect(host.textContent).toContain('26 个候选')
    const candidateNames = () => Array.from(host.querySelectorAll('[aria-label="当前预测快照"] tbody tr')).map(row => row.children[1]?.firstChild?.textContent)
    expect(candidateNames()).toContain('股票25')
    expect(candidateNames()).not.toContain('股票26')
    const next = host.querySelector('[data-testid="candidate-next"]')
    expect(next).not.toBeNull()
    await act(async () => next?.dispatchEvent(new MouseEvent('click', { bubbles: true })))
    expect(candidateNames()).toContain('股票26')
    expect(host.textContent).toContain('第 2 / 2 页')
  } finally {
    await act(async () => root.unmount())
    client.clear()
    host.remove()
  }
})

it('shows previous-session predictions as pending until outcomes settle', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(limitForecastKeys.live(), { as_of: null, feature_date: '2026-11-30', target_date: '2026-12-01', model_version: 'v1', covered: 1, universe: 1, rows: [], requested: [], state: 'ready' })
  client.setQueryData(limitForecastKeys.review(), { dates: ['2026-11-28'], date: '2026-11-28', feature_date: '2026-11-27', rows: [], weekly: null })
  client.setQueryData(limitForecastKeys.previousReview(), {
    dates: ['2026-11-28'], date: '2026-11-28', feature_date: '2026-11-27', threshold: 0.2, state: 'pending',
    counts: { hit: 0, missed: 0, false_positive: 0, pending: 1 },
    rows: [{ symbol: '600000.SH', name: '浦发银行', probability: 0.25, outcome: 'pending', reasons: ['当日分组与历史样本'] }], weekly: null,
  })
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  try {
    await act(async () => root.render(<QueryClientProvider client={client}><LimitForecast /></QueryClientProvider>))
    const previousButton = Array.from(host.querySelectorAll('button')).find(button => button.textContent === '上一交易日快照')
    expect(previousButton).toBeDefined()
    await act(async () => previousButton?.dispatchEvent(new MouseEvent('click', { bubbles: true })))
    expect(host.textContent).toContain('待行情核验')
    expect(host.textContent).toContain('当日分组与历史样本')
    expect(host.textContent).toContain('浦发银行')
  } finally {
    await act(async () => root.unmount())
    client.clear()
    host.remove()
  }
})

it('keeps dates, recorded threshold, state, and zero counts for empty snapshots', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(limitForecastKeys.live(), { as_of: null, feature_date: '2026-11-30', target_date: '2026-12-01', model_version: 'v1', covered: 1, universe: 1, rows: [], requested: [], state: 'ready' })
  client.setQueryData(limitForecastKeys.review(), {
    dates: ['2026-11-28'], date: '2026-11-28', feature_date: '2026-11-27', threshold: 0.4, state: 'settled',
    counts: { hit: 0, missed: 0, false_positive: 0, pending: 0 }, rows: [], weekly: null,
  })
  client.setQueryData(limitForecastKeys.previousReview(), {
    dates: ['2026-11-28'], date: '2026-12-01', feature_date: '2026-11-30', threshold: 0.4, state: 'pending',
    counts: { hit: 0, missed: 0, false_positive: 0, pending: 0 }, rows: [], weekly: null,
  })
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  try {
    await act(async () => root.render(<QueryClientProvider client={client}><LimitForecast /></QueryClientProvider>))
    expect(host.textContent).toContain('预测特征日 2026-11-27 · 目标交易日 2026-11-28')
    expect(host.textContent).toContain('已结算')
    expect(host.textContent).toContain('该快照没有股票严格超过 40.0% 门槛')
    expect(host.textContent).toContain('预测成功0')

    const previousButton = Array.from(host.querySelectorAll('button')).find(button => button.textContent === '上一交易日快照')
    await act(async () => previousButton?.dispatchEvent(new MouseEvent('click', { bubbles: true })))
    expect(host.textContent).toContain('预测特征日 2026-11-30 · 目标交易日 2026-12-01')
    expect(host.textContent).toContain('待行情核验')
    expect(host.textContent).toContain('该快照没有股票严格超过 40.0% 门槛')
    expect(host.textContent).toContain('待行情核验0')
  } finally {
    await act(async () => root.unmount())
    client.clear()
    host.remove()
  }
})
