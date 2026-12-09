import type { PaperCompareRow, PaperLiveValuation } from '@/lib/api'

/** Use exact live valuations when the endpoint is available; old servers keep /compare values. */
export function mergePaperLiveValuations(
  rows: PaperCompareRow[],
  valuations: PaperLiveValuation[],
  authoritative: boolean,
): PaperCompareRow[] {
  const byAccount = new Map(valuations.map(value => [value.account, value]))
  return rows.map(row => {
    const live = byAccount.get(row.account)
    if (live) {
      return {
        ...row,
        live_total: live.live_total,
        live_pnl_pct: live.live_pnl_pct,
        live_quote_at_ms: live.live_quote_at_ms,
        day_pnl: live.day_pnl ?? row.day_pnl,
        estimating: live.live_total != null,
      }
    }
    if (authoritative) {
      return {
        ...row,
        live_total: null,
        live_pnl_pct: null,
        live_quote_at_ms: null,
        estimating: false,
      }
    }
    return row
  })
}
