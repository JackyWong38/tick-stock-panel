import { expect, it } from 'vitest'
import { getBenchmarkCoverage } from './benchmarkCoverage'

const equityCurve = [
  { date: '2026-01-02', value: 100 },
  { date: '2026-01-05', value: 105 },
  { date: '2026-01-06', value: 110 },
]

it('rejects a benchmark that starts after the strategy comparison period', () => {
  const coverage = getBenchmarkCoverage(equityCurve, [
    { date: '2026-01-05', close: 3200 },
    { date: '2026-01-06', close: 3250 },
  ])

  expect(coverage.status).toBe('missing')
  expect(coverage.missingDates).toEqual(['2026-01-02'])
  expect(coverage.benchmarkStartDate).toBe('2026-01-05')
  expect(coverage.return).toBeNull()
})

it('rejects a benchmark with an interior trading-date gap', () => {
  const coverage = getBenchmarkCoverage(equityCurve, [
    { date: '2026-01-02', close: 3200 },
    { date: '2026-01-06', close: 3250 },
  ])

  expect(coverage.status).toBe('missing')
  expect(coverage.missingDates).toEqual(['2026-01-05'])
  expect(coverage.return).toBeNull()
})

it('counts a zero-equity final date when checking benchmark coverage', () => {
  const coverage = getBenchmarkCoverage([
    ...equityCurve,
    { date: '2026-01-07', value: 0 },
  ], [
    { date: '2026-01-02', close: 3200 },
    { date: '2026-01-05', close: 3240 },
    { date: '2026-01-06', close: 3280 },
  ])

  expect(coverage.status).toBe('missing')
  expect(coverage.missingDates).toEqual(['2026-01-07'])
  expect(coverage.return).toBeNull()
})

it('calculates the return from the strategy dates only when coverage is complete', () => {
  const coverage = getBenchmarkCoverage(equityCurve, [
    { date: '2026-01-01', close: 3100 }, // previous-session warmup
    { date: '2026-01-02', close: 3200 },
    { date: '2026-01-05', close: 3240 },
    { date: '2026-01-06', close: 3280 },
    { date: '2026-01-07', close: 3300 },
  ], '2026-01-02', '2026-01-06')

  expect(coverage.status).toBe('complete')
  expect(coverage.expectedDates).toEqual(['2026-01-02', '2026-01-05', '2026-01-06'])
  expect(coverage.return).toBeCloseTo(3280 / 3200 - 1)
})

it('does not let a previous-session warmup price fill a missing first in-period date', () => {
  const coverage = getBenchmarkCoverage([
    { date: '2026-01-01', value: 100 }, // previous-session warmup
    ...equityCurve,
  ], [
    { date: '2026-01-01', close: 3100 },
    { date: '2026-01-05', close: 3240 },
    { date: '2026-01-06', close: 3280 },
  ], '2026-01-02', '2026-01-06')

  expect(coverage.status).toBe('missing')
  expect(coverage.expectedDates).toEqual(['2026-01-02', '2026-01-05', '2026-01-06'])
  expect(coverage.missingDates).toEqual(['2026-01-02'])
  expect(coverage.return).toBeNull()
})

it('reports benchmark data as unavailable when there are no valid benchmark prices', () => {
  const coverage = getBenchmarkCoverage(equityCurve, [])

  expect(coverage.status).toBe('unavailable')
  expect(coverage.missingDates).toEqual(equityCurve.map(point => point.date))
  expect(coverage.return).toBeNull()
})
