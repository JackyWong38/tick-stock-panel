// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, type Bagholder50History, type Bagholder50Summary } from '@/lib/api'
import { Bagholder50Page } from './Page'

vi.mock('@/extensions/stockPreview', () => ({ openStockPreview: vi.fn(() => true) }))
vi.mock('./HistoryChart', () => ({ Bagholder50HistoryChart: () => <div data-testid="history-chart" /> }))

const summary: Bagholder50Summary = {
  latest_date: '2026-12-16',
  latest_point: 0.1863,
  annualized_return: -0.5436,
  recent_returns: { '1d': -0.01, '5d': 0.02, '20d': null },
  published_at: '2026-12-16T18:00:00+08:00',
  expected_update_time: '2026-12-17T18:00:00+08:00',
  selected_view: 'avoid_tomorrow',
  views: {
    holdings_today: {
      status: 'ready', signal_date: '2026-12-16', trade_date: '2026-12-16',
      items: [{ ts_code: '600000.SH', name: '浦发银行', today_return: 0.0123, bagholder_rank: 1, bagholder_score: 0.92 }],
    },
    avoid_tomorrow: {
      status: 'ready', signal_date: '2026-12-16', trade_date: '2026-12-17',
      items: [{ ts_code: '000001.SZ', name: '平安银行', today_return: -0.0234, bagholder_rank: 2, bagholder_score: 0.81 }],
    },
  },
}
const history: Bagholder50History = {
  points: [{ date: '2026-12-15', close: 0.19 }, { date: '2026-12-16', close: 0.1863 }],
  publication_start: '2026-07-13',
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(api, 'bagholder50Summary').mockResolvedValue(summary)
  vi.spyOn(api, 'bagholder50History').mockResolvedValue(history)
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
  vi.restoreAllMocks()
})

async function renderPage() {
  await act(async () => {
    root.render(<QueryClientProvider client={client}><Bagholder50Page /></QueryClientProvider>)
  })
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
}

it('uses the server-selected view as the initial tab and keeps the recommendation visible after switching', async () => {
  await renderPage()

  expect(host.querySelector('[aria-label="韭菜50名单类型"] [role="tab"][aria-selected="true"]')?.textContent).toContain('下个交易日避雷')
  expect(host.textContent).toContain('平安银行')
  expect(host.textContent).toContain('默认视图：下个交易日避雷')
  expect(host.textContent).toContain('18:00 北京时间')

  const todayTab = Array.from(host.querySelectorAll('[role="tab"]')).find(tab => tab.textContent?.includes('今日持有'))
  await act(async () => (todayTab as HTMLButtonElement).click())
  expect(host.querySelector('[aria-label="韭菜50名单类型"] [role="tab"][aria-selected="true"]')?.textContent).toContain('今日持有')
  expect(host.textContent).toContain('浦发银行')
  expect(host.textContent).toContain('默认视图：下个交易日避雷')
})

it('shows a pending state when the selected view has not been published', async () => {
  vi.mocked(api.bagholder50Summary).mockResolvedValue({
    ...summary,
    views: { ...summary.views, avoid_tomorrow: { status: 'not_ready', signal_date: null, trade_date: null, items: [] } },
  })
  await renderPage()

  expect(host.querySelector('[aria-label="韭菜50名单类型"] [role="tab"][aria-selected="true"]')?.textContent).toContain('下个交易日避雷')
  expect(host.textContent).toContain('下个交易日避雷名单待发布')
  expect(host.textContent).not.toContain('平安银行')
})
