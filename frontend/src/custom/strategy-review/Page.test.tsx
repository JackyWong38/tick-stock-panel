// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { StrategyReviewObservation, StrategyReviewPick, StrategyReviewStrategy } from '@/lib/api'
import { QK } from '@/lib/queryKeys'

vi.mock('@/lib/api', () => ({
  api: {
    strategyReviewStrategies: vi.fn(),
    strategyReviewPicks: vi.fn(),
    strategyReviewObservations: vi.fn(),
  },
}))

vi.mock('@/extensions/stockPreview', () => ({ openStockPreview: vi.fn(() => true) }))

import { api } from '@/lib/api'
import extension from './extension'
import { StrategyReviewPage } from './Page'

const strategy: StrategyReviewStrategy = {
  strategy_id: 'daily_breakout',
  name: '日线突破',
  availability: 'ready',
  message: null,
  last_run_date: '2026-11-30',
  last_run_status: 'ok',
  total: 4,
  pending: 1,
  observing: 0,
  closed: 4,
  incomplete: 1,
  unfilled: 0,
  wins: 2,
  losses: 0,
  flat: 1,
  win_rate: 2 / 3,
  avg_return: 0.04,
}

const pick: StrategyReviewPick = {
  id: 9,
  strategy_id: 'daily_breakout',
  strategy_name: '日线突破',
  symbol: '600000.SH',
  name: '浦发银行',
  signal_date: '2026-11-30',
  status: 'closed',
  entry_date: '2026-12-01',
  entry_price: 10,
  last_date: '2026-12-02',
  last_price: 11.25,
  hold_days: 2,
  exit_date: '2026-12-02',
  exit_price: 11.25,
  exit_reason: 'max_hold',
  return_pct: 0.125,
  issue: null,
  rules: {
    max_hold_days: 2,
    stop_loss: -0.05,
    take_profit: 0.1,
    trailing_stop: null,
    trailing_take_profit_activate: null,
    trailing_take_profit_drawdown: null,
    exit_signals: [],
  },
  stop_price: 9.5,
  target_price: 11,
}

const observation: StrategyReviewObservation = {
  date: '2026-12-02',
  open: 11,
  high: 11.5,
  low: 10.9,
  close: 11.25,
  return_pct: 0.125,
  stop_price: 9.5,
  target_price: 11,
  event: 'max_hold',
}

function setup() {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } })
  const filters = { strategy_id: undefined, signal_date: undefined, status: undefined, limit: 50, offset: 0 }
  client.setQueryData(QK.strategyReviewStrategies, { as_of: '2026-11-30', strategies: [strategy] })
  client.setQueryData(QK.strategyReviewPicks(filters), { items: [pick], total: 1 })
  return {
    host,
    render: async () => act(async () => {
      root.render(<QueryClientProvider client={client}><StrategyReviewPage /></QueryClientProvider>)
      await new Promise(resolve => setTimeout(resolve, 20))
    }),
    click: async (button: HTMLButtonElement) => act(async () => {
      button.click()
      await new Promise(resolve => setTimeout(resolve, 20))
    }),
    dispose: async () => {
      await act(async () => root.unmount())
      client.clear()
      host.remove()
    },
  }
}

beforeEach(() => {
  vi.mocked(api.strategyReviewStrategies).mockResolvedValue({ as_of: '2026-11-30', strategies: [strategy] })
  vi.mocked(api.strategyReviewPicks).mockResolvedValue({ items: [pick], total: 1 })
  vi.mocked(api.strategyReviewObservations).mockResolvedValue({ items: [observation] })
})

afterEach(() => vi.unstubAllGlobals())

it('registers a dedicated strategy review route and sidebar entry', () => {
  expect(extension.routes?.[0]?.path).toBe('/strategy-review')
  expect(extension.navigation?.[0]?.label).toBe('策略复盘')
  expect(extension.navigation?.[0]?.routeId).toBe(extension.routes?.[0]?.id)
})

it('shows strategy win rate and daily tracking, loading observations only when expanded', async () => {
  const ui = setup()
  try {
    await ui.render()
    expect(ui.host.textContent).toContain('66.67%')
    expect(ui.host.textContent).toContain('1 条已结束记录数据不足')
    expect(ui.host.textContent).toContain('次日入场')
    expect(ui.host.textContent).toContain('+12.50%')
    expect(api.strategyReviewStrategies).not.toHaveBeenCalled()
    expect(api.strategyReviewPicks).not.toHaveBeenCalled()
    expect(api.strategyReviewObservations).not.toHaveBeenCalled()

    const expand = ui.host.querySelector<HTMLButtonElement>('button[aria-label="查看 浦发银行 的跟踪详情"]')
    expect(expand).not.toBeNull()
    await ui.click(expand!)
    expect(api.strategyReviewObservations).toHaveBeenCalledWith(pick.id)
    expect(ui.host.textContent).toContain('达到持有期限')
    expect(ui.host.textContent).not.toContain('max_hold')
  } finally {
    await ui.dispose()
  }
})
