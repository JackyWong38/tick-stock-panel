export interface HoldingPosition {
  symbol: string
  name?: string | null
  quantity: number
  cost_price?: number | null
  market_price?: number | null
}

export interface HoldingsInput {
  positions: HoldingPosition[]
  confirmation_note?: string
}

export interface HoldingsSnapshot extends HoldingsInput {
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
}
