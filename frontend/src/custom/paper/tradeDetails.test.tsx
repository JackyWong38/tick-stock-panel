// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import type { PaperFill, PaperOrder, PaperRound } from '@/lib/api'
import { openStockPreview } from '@/extensions/stockPreview'
import { fillPoint, orderPoint, PaperExecutionLine, PaperStockButton, roundPoints } from './tradeDetails'

vi.mock('@/extensions/stockPreview', () => ({ openStockPreview: vi.fn(() => true) }))

const buy: PaperFill = {
  seq: 1,
  order_id: 'buy-1',
  symbol: '600000.SH',
  asset_type: 'stock',
  side: 'buy',
  ts: '2026-12-02T10:01:46+08:00',
  date: '2026-12-02',
  execution_at: '2026-12-02T02:01:45Z',
  execution_time_kind: 'intraday',
  price: 10.027,
  trade_reason: { code: 'signal', label: '策略买点', strategy_name: '演示策略', signals: ['放量突破'] },
}

const sell: PaperFill = {
  ...buy,
  seq: 2,
  order_id: 'sell-2',
  side: 'sell',
  ts: '2026-12-07T16:40:00+08:00',
  date: '2026-12-04',
  execution_at: '2026-12-04T09:30:00+08:00',
  execution_time_kind: 'open',
  price: 9.515,
  trade_reason: { code: 'stop_loss', label: '策略止损' },
}

const round: PaperRound = {
  symbol: '600000.SH',
  open_date: buy.date,
  close_date: sell.date,
  entry_order_id: buy.order_id,
  exit_order_id: sell.order_id,
  qty: 100,
  pnl: -66,
  pnl_pct: -6,
  holding_days: 2,
}

const order: PaperOrder = {
  id: 'buy-1',
  symbol: '600000.SH',
  asset_type: 'stock',
  side: 'buy',
  qty: 100,
  order_type: 'market',
  status: 'filled',
  source: 'strategy-exec:legacy:signal',
  created_at: '2026-12-02T10:01:05+08:00',
  filled_at: buy.ts,
  postponed: 0,
}

afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

it('shows market execution, price and actual strategy reason in Beijing time', () => {
  const point = orderPoint(order, buy)
  expect(point).toEqual(fillPoint(buy))
  expect(point).toMatchObject({ date: '2026-12-02', time: '10:01:45', price: 10.027, side: 'buy' })
  const view = renderToStaticMarkup(<PaperExecutionLine point={point} />)
  expect(view).toContain('10:01:45')
  expect(view).toContain('策略买点 · 演示策略 · 放量突破')
  expect(view).not.toContain('10:01:46')
  expect(orderPoint({ ...order, status: 'pending' }, buy)).toBeNull()
})

it('does not plot ledger booking time or a timestamp from another market day', () => {
  const unknown = fillPoint({ ...sell, execution_at: null, execution_time_kind: 'unknown' })
  expect(unknown).toMatchObject({ time: null, date: '2026-12-04', price: 9.515 })
  expect(fillPoint({ ...sell, execution_at: sell.ts })?.time).toBeNull()
  const view = renderToStaticMarkup(<PaperExecutionLine point={unknown} />)
  expect(view).toContain('成交时刻未记录')
  expect(view).not.toContain('16:40:00')
  const booked = fillPoint({ ...buy, execution_at: null, execution_time_kind: 'unknown' })
  expect(booked).toMatchObject({ time: null, recordedTime: '10:01:46' })
  expect(renderToStaticMarkup(<PaperExecutionLine point={booked} />)).toContain('记账 10:01:46')
})

it('opens stock details with the original dates, prices and reasons of both FIFO legs', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const { buy: first, sell: last } = roundPoints(round, new Map([['buy-1', buy], ['sell-2', sell]]))
  expect(first?.time).toBe('10:01:45')
  expect(last).toMatchObject({ date: '2026-12-04', time: '09:30:00', price: 9.515, reason: '策略止损', timeLabel: '按开盘价撮合' })

  const host = document.createElement('div')
  const root = createRoot(host)
  try {
    await act(async () => root.render(<PaperStockButton symbol={round.symbol} name="浦发银行" points={[first, last]} />))
    host.querySelector('button')?.click()
    expect(openStockPreview).toHaveBeenCalledWith({
      symbol: '600000.SH', name: '浦发银行', tradePoints: [first, last],
    })
  } finally {
    await act(async () => root.unmount())
  }
})
