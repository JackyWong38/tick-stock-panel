import { describe, expect, it } from 'vitest'
import { calculateFinancialIndependence, calculateMonthlyDca, calculateRebalance } from './wealthMath'

describe('calculateRebalance', () => {
  it('returns target holdings and conserved buy/sell differences', () => {
    const result = calculateRebalance(
      { stocks: 60, bonds: 30, cash: 10 },
      { stocks: 80, bonds: 15, cash: 5 },
    )

    expect(result).not.toBeNull()
    expect(result?.total).toBe(100)
    expect(result?.targetAmounts).toEqual({ stocks: 80, bonds: 15, cash: 5 })
    expect(result?.changes).toEqual({ stocks: 20, bonds: -15, cash: -5 })
    expect(result?.netChange).toBeCloseTo(0)
  })

  it('accepts zero balances but waits for missing amounts or invalid targets', () => {
    expect(calculateRebalance(
      { stocks: 0, bonds: 0, cash: 0 },
      { stocks: 80, bonds: 20, cash: 0 },
    )?.total).toBe(0)
    expect(calculateRebalance(
      { stocks: 100, bonds: null, cash: 0 },
      { stocks: 80, bonds: 20, cash: 0 },
    )).toBeNull()
    expect(calculateRebalance(
      { stocks: -1, bonds: 0, cash: 0 },
      { stocks: 80, bonds: 20, cash: 0 },
    )).toBeNull()
    expect(calculateRebalance(
      { stocks: 100, bonds: 0, cash: 0 },
      { stocks: 80, bonds: 15, cash: 0 },
    )).toBeNull()
    expect(calculateRebalance(
      { stocks: Number.MAX_VALUE, bonds: Number.MAX_VALUE, cash: 0 },
      { stocks: 80, bonds: 20, cash: 0 },
    )).toBeNull()
  })
})

describe('calculateMonthlyDca', () => {
  it('treats a blank input as missing instead of silently using zero', () => {
    expect(calculateMonthlyDca({ monthlyContribution: null, years: 10, annualReturnPercent: 0 })).toBeNull()
  })

  it('supports a zero return rate with month-end contributions', () => {
    const result = calculateMonthlyDca({ monthlyContribution: 100, years: 2, annualReturnPercent: 0 })
    expect(result?.months).toBe(24)
    expect(result?.totalContributions).toBe(2400)
    expect(result?.projectedValue).toBe(2400)
    expect(result?.estimatedGrowth).toBe(0)
  })

  it('keeps finite contributions when a nonzero return is very close to zero', () => {
    const result = calculateMonthlyDca({ monthlyContribution: 100, years: 2, annualReturnPercent: 1e-14 })
    expect(result?.projectedValue).toBeCloseTo(2400, 8)
  })

  it('compounds earlier monthly contributions and rejects negative contributions', () => {
    const result = calculateMonthlyDca({ monthlyContribution: 100, years: 1, annualReturnPercent: 12 })
    expect(result?.projectedValue).toBeGreaterThan(1200)
    expect(calculateMonthlyDca({ monthlyContribution: -1, years: 1, annualReturnPercent: 12 })).toBeNull()
    expect(calculateMonthlyDca({ monthlyContribution: 100, years: 1, annualReturnPercent: -101 })).toBeNull()
    expect(calculateMonthlyDca({ monthlyContribution: 100, years: 101, annualReturnPercent: 12 })).toBeNull()
  })
})

describe('calculateFinancialIndependence', () => {
  it('uses the editable withdrawal rate and reserve months', () => {
    const result = calculateFinancialIndependence({
      monthlyExpenses: 10_000,
      monthlyPassiveIncome: 2_000,
      currentInvestableAssets: 1_000_000,
      withdrawalRatePercent: 4,
      reserveMonths: 6,
    })
    expect(result).toEqual({
      monthlyGap: 8_000,
      annualGap: 96_000,
      targetPortfolio: 2_400_000,
      portfolioShortfall: 1_400_000,
      portfolioSurplus: 0,
      reserveTarget: 60_000,
    })
  })

  it('accepts zero amounts, reports missing assets separately, and rejects zero withdrawal rate or negatives', () => {
    const result = calculateFinancialIndependence({
      monthlyExpenses: 0,
      monthlyPassiveIncome: 0,
      currentInvestableAssets: null,
      withdrawalRatePercent: 4,
      reserveMonths: 0,
    })
    expect(result?.targetPortfolio).toBe(0)
    expect(result?.portfolioShortfall).toBeNull()
    expect(result?.reserveTarget).toBe(0)
    expect(calculateFinancialIndependence({
      monthlyExpenses: 100,
      monthlyPassiveIncome: 0,
      currentInvestableAssets: 0,
      withdrawalRatePercent: 0,
      reserveMonths: 6,
    })).toBeNull()
    expect(calculateFinancialIndependence({
      monthlyExpenses: -1,
      monthlyPassiveIncome: 0,
      currentInvestableAssets: 0,
      withdrawalRatePercent: 4,
      reserveMonths: 6,
    })).toBeNull()
  })
})
