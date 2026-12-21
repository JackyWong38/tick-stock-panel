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
    strategyReviewRefresh: vi.fn(),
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
  review_mode: 'trade',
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

function setup({ strategies = [strategy], total = 1, overview }: {
  strategies?: StrategyReviewStrategy[]; total?: number
  overview?: { as_of: string; target_date: string; collecting: boolean; coverage: { total: number; completed: number; failed: number; waiting: number; with_picks: number } }
} = {}) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } })
  const filters = { strategy_id: undefined, signal_date: undefined, status: undefined, limit: 50, offset: 0 }
  client.setQueryData(QK.strategyReviewStrategies, { as_of: '2026-11-30', strategies, ...overview })
  client.setQueryData(QK.strategyReviewPicks(filters), { items: [pick], total })
  return {
    host,
    render: async () => act(async () => {
      root.render(<QueryClientProvider client={client}><StrategyReviewPage /></QueryClientProvider>)
      await new Promise(resolve => setTimeout(resolve, 20))
    }),
    click: async (button: HTMLButtonElement) => {
      await act(async () => button.click())
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
    },
    dispose: async () => {
      await act(async () => root.unmount())
      client.clear()
      host.remove()
    },
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.strategyReviewStrategies).mockResolvedValue({ as_of: '2026-11-30', strategies: [strategy] })
  vi.mocked(api.strategyReviewRefresh).mockResolvedValue({ status: 'queued' })
  vi.mocked(api.strategyReviewPicks).mockResolvedValue({ items: [pick], total: 1 })
  vi.mocked(api.strategyReviewObservations).mockResolvedValue({ items: [observation] })
})

it('sorts the strategy list numerically in both directions and keeps missing win rates last', async () => {
  const lower = { ...strategy, strategy_id: 'low', name: '低位观察', win_rate: 0.1 }
  const missing = { ...strategy, strategy_id: 'waiting', name: '等待结算', win_rate: null, last_run_date: null }
  const ui = setup({ strategies: [lower, missing, strategy] })
  try {
    await ui.render()
    const table = ui.host.querySelector<HTMLTableElement>('table[aria-labelledby="strategy-performance-title"]')!
    const names = () => Array.from(table.querySelectorAll('tbody th button'), button => button.textContent?.trim())
    const winRate = Array.from(table.querySelectorAll('thead button')).find(button => button.textContent === '胜率') as HTMLButtonElement
    await ui.click(winRate)
    expect(names()).toEqual(['日线突破', '低位观察', '等待结算'])
    expect(winRate.closest('th')?.getAttribute('aria-sort')).toBe('descending')
    await ui.click(winRate)
    expect(names()).toEqual(['低位观察', '日线突破', '等待结算'])
    expect(winRate.closest('th')?.getAttribute('aria-sort')).toBe('ascending')
    await ui.click(table.querySelector<HTMLButtonElement>('tbody th button')!)
    expect(api.strategyReviewPicks).toHaveBeenLastCalledWith(expect.objectContaining({ strategy_id: 'low', offset: 0 }))
  } finally {
    await ui.dispose()
  }
})

it('runs daily sorting against all filtered records, resets pagination, and opens the sorted record', async () => {
  const secondPagePick = { ...pick, id: 15, symbol: '000001.SZ', name: '平安银行', return_pct: 0.3 }
  vi.mocked(api.strategyReviewPicks).mockImplementation(async filters => ({
    items: filters?.offset || filters?.sort_by === 'return_pct' ? [secondPagePick] : [pick], total: 51,
  }))
  const ui = setup({ total: 51 })
  try {
    await ui.render()
    const byText = (text: string) => Array.from(ui.host.querySelectorAll('button')).find(button => button.textContent?.trim() === text)!
    await ui.click(byText('下一页'))
    expect(api.strategyReviewPicks).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 50, sort_by: 'signal_date' }))
    const header = byText('收益 / 价格')
    await ui.click(header)
    expect(api.strategyReviewPicks).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0, sort_by: 'return_pct', sort_dir: 'desc' }))
    expect(header.closest('th')?.getAttribute('aria-sort')).toBe('descending')
    expect(ui.host.textContent).toContain('第 1 / 2 页')
    await ui.click(header)
    expect(api.strategyReviewPicks).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0, sort_by: 'return_pct', sort_dir: 'asc' }))
    const expand = ui.host.querySelector<HTMLButtonElement>('button[aria-label="查看 平安银行 的跟踪详情"]')!
    await ui.click(expand)
    expect(api.strategyReviewObservations).toHaveBeenLastCalledWith(secondPagePick.id)
  } finally {
    await ui.dispose()
  }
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

it('shows review coverage, separates observations, and queues latest-day completion', async () => {
  const observationStrategy: StrategyReviewStrategy = {
    ...strategy, strategy_id: 'observe_me', name: '观察策略', review_mode: 'observation',
    observation_count: 4, reconstructed_count: 1,
  }
  vi.mocked(api.strategyReviewStrategies).mockResolvedValue({
    as_of: '2026-11-30', target_date: '2026-12-01', collecting: false,
    coverage: { total: 2, completed: 2, failed: 0, waiting: 0, with_picks: 1 },
    strategies: [strategy, observationStrategy],
  })
  const ui = setup({ strategies: [strategy, observationStrategy], overview: {
    as_of: '2026-11-30', target_date: '2026-12-01', collecting: false,
    coverage: { total: 2, completed: 2, failed: 0, waiting: 0, with_picks: 1 },
  } })
  try {
    await ui.render()
    expect(ui.host.textContent).toContain('完成 2/2')
    expect(ui.host.textContent).toContain('观察策略')
    expect(ui.host.textContent).toContain('历史补录')
    const mode = ui.host.querySelector<HTMLSelectElement>('[aria-label="复盘策略类型"]')!
    await act(async () => {
      mode.value = 'observation'
      mode.dispatchEvent(new Event('change', { bubbles: true }))
    })
    expect(ui.host.textContent).toContain('观察策略')
    const strategyTable = ui.host.querySelector<HTMLTableElement>('table[aria-labelledby="strategy-performance-title"]')!
    expect(strategyTable.textContent).not.toContain('日线突破')
    const supplement = Array.from(ui.host.querySelectorAll('button')).find(button => button.textContent?.includes('补录最近交易日'))!
    await ui.click(supplement)
    expect(api.strategyReviewRefresh).toHaveBeenCalledOnce()
  } finally {
    await ui.dispose()
  }
})
