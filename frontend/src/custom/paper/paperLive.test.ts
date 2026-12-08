import { expect, it } from 'vitest'
import type { PaperCompareRow } from '@/lib/api'
import { mergePaperLiveValuations } from './paperLive'

const row = (account: string, total = 1000): PaperCompareRow => ({
  account,
  name: account,
  status: 'active',
  initial_cash: 1000,
  fees: { commission_pct: 0, stamp_tax_pct: 0, slippage_bps: 0 },
  total,
  cash: total,
  market_value: 0,
  total_pnl: total - 1000,
  pnl_pct: total - 1000,
  rounds: 0,
  win_rate: 0,
  profit_loss_ratio: null,
  avg_holding_days: 0,
  realized_pnl: 0,
  max_drawdown: null,
  nav: [{ date: '2026-12-07', nav: 1000 }, { date: '2026-12-08', nav: 1010 }],
})

it('overlays only returned accounts and preserves settled values for the others', () => {
  const merged = mergePaperLiveValuations(
    [row('alpha'), { ...row('beta', 1010), estimating: true, live_total: 990, live_pnl_pct: -1 }],
    [{ account: 'alpha', live_total: 1080, live_pnl_pct: 8, live_quote_at_ms: Date.parse('2026-12-08T03:00:00Z') }],
    true,
  )

  expect(merged.map(item => [item.account, item.estimating, item.live_total])).toEqual([
    ['alpha', true, 1080],
    ['beta', false, null],
  ])
  expect(merged[1]).toMatchObject({ total: 1010, pnl_pct: 10, live_pnl_pct: null })
  expect(merged[0].nav).toEqual(row('alpha').nav)
})

it('keeps legacy /compare live fields when the lean endpoint is unavailable', () => {
  const legacy = { ...row('alpha'), estimating: true, live_total: 1050, live_pnl_pct: 5 }
  expect(mergePaperLiveValuations([legacy], [], false)[0]).toMatchObject({
    estimating: true,
    live_total: 1050,
    live_pnl_pct: 5,
  })
})
