export type ResearchStatus = 'available' | 'empty' | 'unsupported_market' | 'sdk_missing' | 'opend_unavailable' | 'opend_timeout' | 'entitlement_missing' | 'provider_error'

export interface FutuSection<T> {
  provider: string
  status: ResearchStatus
  provider_time?: string | null
  source_url?: string | null
  documentation_url?: string | null
  data?: T | null
  error?: string | null
}

export interface AnalystConsensus {
  rating?: number | null
  total?: number | null
  lowest?: number | null
  average?: number | null
  highest?: number | null
  buy?: number | null
  hold?: number | null
  sell?: number | null
  strong_buy?: number | null
  underperform?: number | null
}

export interface AnalystRating {
  institution?: string | null
  analyst?: string | null
  rating?: number | null
  target_price?: number | null
  recommendation_date_str?: string | null
  update_time_str?: string | null
  rating_url?: string | null
}

export interface MorningstarReport {
  star_rating?: number | null
  star_update_time_str?: string | null
  rating_type?: number | string | null
  fair_value?: number | null
  economic_moat_label?: string | null
  uncertainty_label?: string | null
  financial_health_label?: string | null
  capital_allocation_label?: string | null
  analyst_report_by_line?: string[] | null
  analyst_report_update_time_str?: string | null
  pdf_url?: string | null
}

export interface FutuResearch {
  symbol: string
  research: {
    analyst_consensus: FutuSection<AnalystConsensus>
    analyst_ratings: FutuSection<AnalystRating[]>
    morningstar_report: FutuSection<MorningstarReport>
  }
}
