export interface DatedEquityPoint {
  date: string
  value?: number | null
}

export interface DatedBenchmarkPoint {
  date: string
  value?: number | null
  close?: number | null
}

export interface BenchmarkCoverage {
  status: 'complete' | 'missing' | 'unavailable' | 'insufficient' | 'no-strategy-dates'
  return: number | null
  expectedDates: string[]
  coveredDates: string[]
  missingDates: string[]
  benchmarkStartDate: string | null
  benchmarkEndDate: string | null
}

const dateOnly = (value: unknown): string | null => {
  const date = String(value ?? '').slice(0, 10)
  return /^\d{4}-\d{2}-\d{2}$/.test(date) ? date : null
}

/** Compare only the strategy's effective trading dates; pre-period warmup rows are excluded. */
export function getBenchmarkCoverage(
  equityCurve: readonly DatedEquityPoint[] | null | undefined,
  benchmarkCurve: readonly DatedBenchmarkPoint[] | null | undefined,
  periodStart?: unknown,
  periodEnd?: unknown,
): BenchmarkCoverage {
  const start = dateOnly(periodStart)
  const end = dateOnly(periodEnd)
  const expectedDates = [...new Set((equityCurve ?? [])
    .map(point => dateOnly(point.date))
    .filter((date): date is string => date !== null && (!start || date >= start) && (!end || date <= end)))].sort()

  const benchmarkByDate = new Map<string, number>()
  for (const point of benchmarkCurve ?? []) {
    const date = dateOnly(point.date)
    const price = Number(point.close ?? point.value)
    if (date && Number.isFinite(price) && price > 0) benchmarkByDate.set(date, price)
  }

  const benchmarkDates = [...benchmarkByDate.keys()].filter(date =>
    (!start || date >= start) && (!end || date <= end),
  ).sort()
  const coveredDates = expectedDates.filter(date => benchmarkByDate.has(date))
  const missingDates = expectedDates.filter(date => !benchmarkByDate.has(date))
  const shared = {
    expectedDates,
    coveredDates,
    missingDates,
    benchmarkStartDate: benchmarkDates[0] ?? null,
    benchmarkEndDate: benchmarkDates.at(-1) ?? null,
  }

  if (expectedDates.length === 0) return { ...shared, status: 'no-strategy-dates', return: null }
  if (benchmarkDates.length === 0) return { ...shared, status: 'unavailable', return: null }
  if (missingDates.length > 0) return { ...shared, status: 'missing', return: null }
  if (expectedDates.length < 2) return { ...shared, status: 'insufficient', return: null }

  const first = benchmarkByDate.get(expectedDates[0])!
  const last = benchmarkByDate.get(expectedDates.at(-1)!)!
  return { ...shared, status: 'complete', return: last / first - 1 }
}

export function benchmarkCoverageMessage(coverage: BenchmarkCoverage): string | null {
  const firstDate = coverage.expectedDates[0]
  const lastDate = coverage.expectedDates.at(-1)
  if (!firstDate || !lastDate || coverage.status === 'complete' || coverage.status === 'no-strategy-dates') return null

  if (coverage.status === 'unavailable') {
    return `当前区间没有有效的上证基准数据（策略交易日 ${firstDate} 至 ${lastDate}），同期收益和超额暂不可计算。`
  }
  if (coverage.status === 'insufficient') {
    return `上证基准只覆盖 ${coverage.coveredDates.join('、')}。策略有效交易日不足 2 天，无法计算同期收益和超额。`
  }

  const shownDates = coverage.missingDates.slice(0, 8).join('、')
  const remaining = coverage.missingDates.length - 8
  const missingText = remaining > 0 ? `${shownDates} 等 ${coverage.missingDates.length} 天` : shownDates
  const actualRange = coverage.benchmarkStartDate && coverage.benchmarkEndDate
    ? `实际基准日期 ${coverage.benchmarkStartDate} 至 ${coverage.benchmarkEndDate}`
    : '没有有效基准日期'
  return `上证基准未完整覆盖策略交易日，缺少 ${missingText}。${actualRange}。同期收益和超额暂不显示。`
}
