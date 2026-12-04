export type ViewStatus = 'positive' | 'negative' | 'mixed' | 'insufficient'

export interface Framework {
  id: string
  title: string
  book: string
  focus: string
  source_url: string
  applies_to: { stock: boolean; etf: boolean }
}

export interface Evidence {
  id: string
  label: string
  value: number | string | null
  unit: string | null
  status: ViewStatus
  basis: string
  as_of: string | null
  detail: string
}

export interface Perspective {
  id: string
  title: string
  status: ViewStatus
  summary: string
  evidence: Evidence[]
  missing: string[]
}

export interface InvestmentEvaluation {
  symbol: string
  name?: string | null
  asset_type: 'stock' | 'etf'
  evaluated_at: string
  as_of: string | null
  price_basis: string | null
  financial_as_of: string | null
  financial_source?: string | null
  supplement_available?: boolean
  supplement_added?: boolean
  frameworks: Perspective[]
  disclaimer: string
}

export interface InvestmentCommentary {
  symbol: string
  commentary: string
  evaluated_at: string
  as_of: string | null
}
