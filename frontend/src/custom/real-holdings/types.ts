export interface HoldingPosition {
  symbol: string
  name?: string | null
  quantity: number
  cost_price?: number | null
  market_price?: number | null
}

export interface ClosedPosition {
  symbol: string
  name?: string | null
  daily_pnl?: number | null
  daily_return_pct?: number | null
}

export interface AccountSummaryInput {
  equity?: number | null
  market_value?: number | null
  position_pct?: number | null
  floating_pnl?: number | null
  available_cash?: number | null
  withdrawable_cash?: number | null
  daily_pnl?: number | null
  daily_return_pct?: number | null
}

export interface AccountSummary extends AccountSummaryInput {
  return_source?: 'broker' | 'estimated' | null
  position_source?: 'broker' | 'derived' | null
  market_value_source?: 'broker' | 'positions' | null
}

export interface LatestHoldingsAccount {
  account_id: string
  snapshot_date: string
  account_summary?: AccountSummary | null
  position_count: number
  positions: HoldingPosition[]
}

export interface HoldingsInput {
  positions: HoldingPosition[]
  confirmation_note?: string
  closed_positions?: ClosedPosition[]
  account_summary?: AccountSummaryInput | null
}

export interface HoldingsSnapshot extends Omit<HoldingsInput, 'account_summary'> {
  account_summary?: AccountSummary | null
  account_id: string
  snapshot_date: string
  confirmed_at: string
  updated_at: string
}

export interface HoldingsHistoryItem {
  snapshot_date: string
  position_count: number
  notification_status: string
}

export interface HoldingsChange {
  symbol: string
  name?: string | null
  prior_quantity: number
  current_quantity: number
  quantity_delta: number
}

export interface HoldingsDetail {
  snapshot: HoldingsSnapshot
  comparison: { is_baseline: boolean; prior_date: string | null; changes: HoldingsChange[] }
  review: { strengths: string[]; weaknesses: string[]; notes: string[] }
  notification: { status: string; message?: string }
}

export interface HoldingsStatus {
  ocr: { provider: string | null; available: boolean; message?: string }
  accounts: string[]
  feishu_configured: boolean
}

export interface HoldingsOcr {
  rows: Array<Omit<HoldingPosition, 'quantity'> & { quantity: number | null }>
  text: string
  layout?: 'ths_mobile'
  warnings?: string[]
  closed_candidates?: ClosedPosition[]
  account_summary?: AccountSummaryInput | null
}
