export type ForecastState = 'ready' | 'warming' | 'stale'
export type ForecastOutcome = 'hit' | 'missed' | 'false_positive'

export interface ForecastRow {
  symbol: string
  name: string
  probability: number
  samples: number
}

export interface ForecastLive {
  as_of: string | null
  feature_date: string | null
  target_date: string | null
  model_version: string | null
  covered: number
  universe: number
  rows: ForecastRow[]
  requested: ForecastRow[]
  state: ForecastState
}

export interface WeeklyReview {
  week: string
  brier: number
  baseline_brier: number
  adopted: boolean
  samples: number
  report: string | null
  observed?: { samples: number; brier: number; baseline_brier: number }
}

export interface ForecastReviewRow {
  symbol: string
  name: string
  probability: number | null
  outcome: ForecastOutcome
}

export interface ForecastReview {
  dates: string[]
  date: string | null
  feature_date: string | null
  rows: ForecastReviewRow[]
  weekly: WeeklyReview | null
}

async function fetchForecast<T>(path: string): Promise<T> {
  const response = await fetch(path, { headers: { Accept: 'application/json' } })
  if (!response.ok) {
    const detail = await response.text().catch(() => '')
    throw new Error(detail || `预测服务请求失败 (${response.status})`)
  }
  return response.json() as Promise<T>
}

function encodeSymbols(symbols: readonly string[]): string {
  return encodeURIComponent(symbols.join(','))
}

export function getLiveForecast(symbols: readonly string[] = []): Promise<ForecastLive> {
  const query = symbols.length ? `?symbols=${encodeSymbols(symbols)}` : ''
  return fetchForecast(`/api/custom/limit-forecast/live${query}`)
}

export function getForecastReview(date?: string): Promise<ForecastReview> {
  const query = date ? `?date=${encodeURIComponent(date)}` : ''
  return fetchForecast(`/api/custom/limit-forecast/review${query}`)
}

export const limitForecastKeys = {
  live: (symbols: readonly string[] = []) => ['custom', 'limit-forecast', 'live', ...symbols] as const,
  review: (date?: string) => ['custom', 'limit-forecast', 'review', date ?? 'latest'] as const,
}

export function formatForecastProbability(probability: number | null | undefined): string | null {
  if (probability == null || !Number.isFinite(probability)) return null
  return `${(probability * 100).toFixed(1)}%`
}
