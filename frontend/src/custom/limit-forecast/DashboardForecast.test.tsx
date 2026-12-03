// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LadderMini } from '@/components/dashboard/widgets'
import { DashboardForecast } from './DashboardForecast'
import { getLiveForecast, getPreviousForecastReview, type ForecastLive, type ForecastReview } from './client'

vi.mock('./client', () => ({
  formatForecastProbability: (value: number | null | undefined) => value == null ? null : `${(value * 100).toFixed(1)}%`,
  getLiveForecast: vi.fn(),
  getPreviousForecastReview: vi.fn(),
  limitForecastKeys: {
    live: (symbols: readonly string[] = []) => ['forecast', 'live', ...symbols],
    previousReview: () => ['forecast', 'previous'],
  },
}))

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.useFakeTimers()
  vi.clearAllMocks()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
  vi.useRealTimers()
})

const live: ForecastLive = {
  as_of: '2026-12-02 14:50', feature_date: '2026-12-02', target_date: '2026-12-03',
  threshold: 0.2, model_version: 'test', covered: 100, universe: 100,
  rows: [{ symbol: '600000.SH', name: '浦发银行', probability: 0.31, samples: 24 }],
  requested: [], state: 'ready',
}

const settledReview: ForecastReview = {
  dates: ['2026-12-02'], date: '2026-12-02', feature_date: '2026-12-01', weekly: null,
  state: 'settled', threshold: 0.2,
  counts: { hit: 2, missed: 3, false_positive: 4, pending: 0 },
  rows: [
    { symbol: '600000.SH', name: '浦发银行', probability: 0.31, outcome: 'hit' },
    { symbol: '000001.SZ', name: '平安银行', probability: null, outcome: 'missed' },
    { symbol: '600001.SH', name: '邯郸钢铁', probability: 0.22, outcome: 'false_positive' },
  ],
}

async function render() {
  await act(async () => root.render(
    <MemoryRouter><QueryClientProvider client={client}><DashboardForecast /></QueryClientProvider></MemoryRouter>,
  ))
  await act(async () => { await vi.advanceTimersByTimeAsync(1) })
}

it('shows next-day candidates, date attribution, review counts, examples and full-page link', async () => {
  vi.mocked(getLiveForecast).mockResolvedValue(live)
  vi.mocked(getPreviousForecastReview).mockResolvedValue(settledReview)
  await render()

  expect(host.textContent).toContain('严格超过 20.0%')
  expect(host.textContent).toContain('目标日 2026-12-03')
  expect(host.textContent).toContain('浦发银行')
  expect(host.textContent).toContain('最近交易日复盘')
  expect(host.textContent).toContain('2026-12-02')
  expect(host.textContent).toContain('漏掉涨停')
  expect(host.textContent).toContain('预测未涨停实例')
  expect(host.querySelector('summary')?.textContent).toContain('展开全部复盘记录（3 只）')
  expect(host.querySelector('a[href="/limit-forecast"]')).not.toBeNull()
})

it('shows a ladder stock probability below the ranking threshold only for the matching feature date', async () => {
  const limit = { limit_up: 10, limit_down: 0, broken: 1, failed: 0, max_boards: 3, seal_rate: 90,
    tiers: [{ boards: 3, count: 1, stocks: [{ symbol: '600000.SH', name: '浦发银行' }] }] }
  vi.mocked(getLiveForecast).mockResolvedValue({
    ...live, requested: [{ symbol: '600000.SH', name: '浦发银行', probability: .15, samples: 100 }],
  })
  const mount = async (forecastDate: string) => {
    await act(async () => root.render(
      <MemoryRouter><QueryClientProvider client={client}>
        <LadderMini limit={limit} forecastDate={forecastDate} onStockClick={vi.fn()} />
      </QueryClientProvider></MemoryRouter>,
    ))
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
  }
  await mount('2026-12-02')
  expect(getLiveForecast).toHaveBeenCalledWith(['600000.SH'])
  expect(host.textContent).toContain('15.0%')
  await mount('2026-12-01')
  expect(host.textContent).not.toContain('15.0%')
})

it('marks the exact previous session unavailable without substituting an older review', async () => {
  vi.mocked(getLiveForecast).mockResolvedValue({ ...live, rows: [] })
  vi.mocked(getPreviousForecastReview).mockResolvedValue({
    ...settledReview, state: 'unavailable', date: null, feature_date: null, rows: [],
    dates: ['2026-11-30'], counts: { hit: 0, missed: 0, false_positive: 0, pending: 0 },
  })
  await render()

  expect(host.textContent).toContain('最近交易日的预测快照暂不可用')
  expect(host.textContent).toContain('最近可用复盘：2026-11-30')
  expect(host.textContent).not.toContain('浦发银行')
})

it('explains pending settlement and data-source or auth failures', async () => {
  vi.mocked(getLiveForecast).mockRejectedValue(new Error('source unavailable'))
  vi.mocked(getPreviousForecastReview).mockResolvedValue({
    ...settledReview, state: 'pending', date: '2026-12-03',
    rows: [{ symbol: '600000.SH', name: '浦发银行', probability: 0.31, outcome: 'pending' }],
    counts: { hit: 0, missed: 0, false_positive: 0, pending: 5 },
  })
  await render()

  expect(host.textContent).toContain('请检查数据源或登录状态')
  expect(host.textContent).toContain('等待收盘核验')
  expect(host.textContent).toContain('该交易日仍在等待收盘行情')
  expect(host.textContent).toContain('待核验候选')
  expect(host.textContent).toContain('浦发银行')
})
