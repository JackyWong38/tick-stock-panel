export const ASSET_KEYS = ['stocks', 'bonds', 'cash'] as const

export type AssetKey = typeof ASSET_KEYS[number]
export type AssetAmounts = Record<AssetKey, number | null>
export type TargetPercentages = Record<AssetKey, number | null>

export interface RebalanceResult {
  total: number
  targetAmounts: Record<AssetKey, number>
  changes: Record<AssetKey, number>
  netChange: number
}

export interface MonthlyDcaInput {
  monthlyContribution: number | null
  years: number | null
  annualReturnPercent: number | null
}

export interface MonthlyDcaResult {
  months: number
  totalContributions: number
  projectedValue: number
  estimatedGrowth: number
  monthlyReturnRate: number
}

export interface FinancialIndependenceInput {
  monthlyExpenses: number | null
  monthlyPassiveIncome: number | null
  currentInvestableAssets: number | null
  withdrawalRatePercent: number | null
  reserveMonths: number | null
}

export interface FinancialIndependenceResult {
  monthlyGap: number
  annualGap: number
  targetPortfolio: number
  portfolioShortfall: number | null
  portfolioSurplus: number | null
  reserveTarget: number
}

function isNonNegative(value: number | null): value is number {
  return value != null && Number.isFinite(value) && value >= 0
}

/** Returns null until every current amount and target percentage is valid. */
export function calculateRebalance(
  current: AssetAmounts,
  targetPercent: TargetPercentages,
): RebalanceResult | null {
  if (!ASSET_KEYS.every(key => isNonNegative(current[key]) && isNonNegative(targetPercent[key]))) return null

  const targetSum = ASSET_KEYS.reduce((sum, key) => sum + (targetPercent[key] as number), 0)
  if (Math.abs(targetSum - 100) > 1e-8) return null

  const total = ASSET_KEYS.reduce((sum, key) => sum + (current[key] as number), 0)
  if (!Number.isFinite(total)) return null
  const targetAmounts = {
    stocks: total * (targetPercent.stocks as number) / 100,
    bonds: total * (targetPercent.bonds as number) / 100,
    cash: 0,
  }
  // Derive the last bucket from the conserved total to avoid rounding drift.
  targetAmounts.cash = total - targetAmounts.stocks - targetAmounts.bonds
  const changes = {
    stocks: targetAmounts.stocks - (current.stocks as number),
    bonds: targetAmounts.bonds - (current.bonds as number),
    cash: targetAmounts.cash - (current.cash as number),
  }
  const netChange = changes.stocks + changes.bonds + changes.cash
  if (![...Object.values(targetAmounts), ...Object.values(changes), netChange].every(Number.isFinite)) return null

  return { total, targetAmounts, changes, netChange }
}

/** Models a fixed contribution made at each month end, with an effective annual return. */
export function calculateMonthlyDca(input: MonthlyDcaInput): MonthlyDcaResult | null {
  const { monthlyContribution, years, annualReturnPercent } = input
  if (!isNonNegative(monthlyContribution) || !isNonNegative(years) || years < 1 || years > 100 || !Number.isInteger(years)) return null
  if (annualReturnPercent == null || !Number.isFinite(annualReturnPercent) || annualReturnPercent < -100) return null

  const annualRate = annualReturnPercent / 100
  const monthlyReturnRate = annualRate === -1 ? -1 : Math.expm1(Math.log1p(annualRate) / 12)
  const months = years * 12
  const contributionFactor = monthlyReturnRate === 0
    ? months
    : Math.expm1(months * Math.log1p(monthlyReturnRate)) / monthlyReturnRate
  const projectedValue = monthlyContribution * contributionFactor
  const totalContributions = monthlyContribution * months
  if (![monthlyReturnRate, projectedValue, totalContributions].every(Number.isFinite)) return null

  return {
    months,
    totalContributions,
    projectedValue,
    estimatedGrowth: projectedValue - totalContributions,
    monthlyReturnRate,
  }
}

/** Calculates the annualized spending gap, portfolio target, and a separate cash reserve. */
export function calculateFinancialIndependence(
  input: FinancialIndependenceInput,
): FinancialIndependenceResult | null {
  const { monthlyExpenses, monthlyPassiveIncome, currentInvestableAssets, withdrawalRatePercent, reserveMonths } = input
  if (!isNonNegative(monthlyExpenses) || !isNonNegative(monthlyPassiveIncome) || !isNonNegative(reserveMonths) || reserveMonths > 1200) return null
  if (withdrawalRatePercent == null || !Number.isFinite(withdrawalRatePercent) || withdrawalRatePercent <= 0 || withdrawalRatePercent > 100) return null
  if (currentInvestableAssets != null && !isNonNegative(currentInvestableAssets)) return null

  const monthlyGap = Math.max(0, monthlyExpenses - monthlyPassiveIncome)
  const annualGap = monthlyGap * 12
  const targetPortfolio = annualGap / (withdrawalRatePercent / 100)
  const portfolioShortfall = currentInvestableAssets == null ? null : Math.max(0, targetPortfolio - currentInvestableAssets)
  const portfolioSurplus = currentInvestableAssets == null ? null : Math.max(0, currentInvestableAssets - targetPortfolio)
  const reserveTarget = monthlyExpenses * reserveMonths
  if (![monthlyGap, annualGap, targetPortfolio, portfolioShortfall, portfolioSurplus, reserveTarget]
    .every(value => value == null || Number.isFinite(value))) return null

  return { monthlyGap, annualGap, targetPortfolio, portfolioShortfall, portfolioSurplus, reserveTarget }
}
