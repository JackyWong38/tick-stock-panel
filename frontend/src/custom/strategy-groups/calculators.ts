/**
 * 策略组页面的纯计算函数。
 *
 * 只做规划与风险算术，不读取行情、不产生交易信号。
 * 数值口径来自 deliverables 文档，UI 负责展示；本文件只负责可测试的公式。
 */

export const A_SHARE_LOT = 100

export interface PositionInput {
  /** 账户可投资资金（元） */
  capital: number
  /** 单笔风险占总资金比例（%） */
  riskPct: number
  /** 计划买入价（元） */
  entry: number
  /** 止损价（元，必须低于买入价） */
  stop: number
  /** 目标价（元，可选） */
  target?: number | null
}

export interface PositionResult {
  valid: boolean
  errors: string[]
  warnings: string[]
  riskPerShare: number
  stopPct: number
  riskAmount: number
  rawShares: number
  /** 按 A 股 100 股整手向下取整 */
  shares: number
  positionValue: number
  positionPct: number
  targetProfit: number | null
  rewardRisk: number | null
}

const finitePositive = (value: number) => Number.isFinite(value) && value > 0

export function positionSize(input: PositionInput): PositionResult {
  const errors: string[] = []
  const warnings: string[] = []
  const { capital, riskPct, entry, stop, target } = input

  if (!finitePositive(capital)) errors.push('账户资金必须大于 0')
  if (!finitePositive(entry)) errors.push('买入价必须大于 0')
  if (!finitePositive(stop)) errors.push('止损价必须大于 0')
  if (!(riskPct > 0)) errors.push('单笔风险比例必须大于 0')
  if (stop >= entry) errors.push('做多止损价必须低于买入价')

  const riskPerShare = entry - stop
  const stopPct = entry > 0 ? (riskPerShare / entry) * 100 : 0
  const riskAmount = capital > 0 && riskPct > 0 ? (capital * riskPct) / 100 : 0
  const rawShares = riskPerShare > 0 ? riskAmount / riskPerShare : 0
  // 价格是两位小数，除法可能把“恰好整手”算成 999.9999999999991；
  // 取整前用 1e-9 手（即 1e-7 股）的容差消掉浮点噪声，避免少买一整手。
  const shares = Number.isFinite(rawShares) && rawShares > 0
    ? Math.floor(rawShares / A_SHARE_LOT + 1e-9) * A_SHARE_LOT
    : 0
  const positionValue = shares * entry
  const positionPct = capital > 0 ? (positionValue / capital) * 100 : 0

  let targetProfit: number | null = null
  let rewardRisk: number | null = null
  if (target != null && Number.isFinite(target) && target > 0) {
    if (target <= entry) {
      warnings.push('目标价应高于买入价，当前目标不构成做多盈利目标')
    } else if (riskPerShare > 0) {
      targetProfit = shares * (target - entry)
      rewardRisk = (target - entry) / riskPerShare
    }
  }

  if (riskPct >= 3) warnings.push('书中单笔风险表述为少于 3%，当前设置已触及或超过上限')
  if (stopPct > 10) warnings.push('止损距离超过 10%，请复核是否过宽或仓位过大')
  if (shares === 0 && errors.length === 0) warnings.push('按 100 股整手计算，风险预算不足一手')
  if (positionValue > capital && shares > 0) warnings.push('整手买入金额超过账户资金，A 股无杠杆时不可执行')

  return {
    valid: errors.length === 0,
    errors,
    warnings,
    riskPerShare,
    stopPct,
    riskAmount,
    rawShares,
    shares,
    positionValue,
    positionPct,
    targetProfit,
    rewardRisk,
  }
}

export interface FinancialFreedomInput {
  /** 年开支（万元） */
  annualExpenses: number
  /** 年被动收入（万元） */
  passiveIncome: number
  /** 年取款率（%） */
  withdrawalRatePct: number
  /** 当前可投资资产（万元） */
  currentAssets: number
  /** 每年新增投入（万元） */
  annualContribution: number
  /** 预期年化收益（%） */
  expectedReturnPct: number
}

export interface FinancialFreedomResult {
  valid: boolean
  error?: string
  /** 年度资金缺口（万元） */
  gap: number
  /** 目标资产 = 缺口 / 取款率（万元） */
  targetAssets: number
  /** 目标资产 / 缺口（倍） */
  multiple: number
  emergencyFund6: number
  emergencyFund12: number
  /** 达到目标的年数；null 表示 120 年内未达到 */
  yearsToTarget: number | null
  monthsToTarget: number | null
  projectedAssets: number | null
  totalContributions: number | null
}

const MAX_YEARS = 120

export function financialFreedom(input: FinancialFreedomInput): FinancialFreedomResult {
  const { annualExpenses, passiveIncome, withdrawalRatePct, currentAssets, annualContribution, expectedReturnPct } = input
  const gap = Math.max(0, annualExpenses - passiveIncome)
  const rate = withdrawalRatePct / 100
  const ret = expectedReturnPct / 100

  if (annualExpenses < 0 || passiveIncome < 0 || currentAssets < 0 || annualContribution < 0) {
    return {
      valid: false, error: '开支、被动收入、资产与新增投入都不能为负数',
      gap: 0, targetAssets: 0, multiple: 0, emergencyFund6: 0, emergencyFund12: 0,
      yearsToTarget: null, monthsToTarget: null, projectedAssets: null, totalContributions: null,
    }
  }
  if (!(rate > 0)) {
    return {
      valid: false, error: '取款率必须大于 0',
      gap, targetAssets: 0, multiple: 0,
      emergencyFund6: Math.max(0, annualExpenses) / 2,
      emergencyFund12: Math.max(0, annualExpenses),
      yearsToTarget: null, monthsToTarget: null, projectedAssets: null, totalContributions: null,
    }
  }
  if (ret <= -1) {
    return {
      valid: false, error: '预期收益不能低于 -100%',
      gap, targetAssets: gap / rate, multiple: gap > 0 ? 1 / rate : 0,
      emergencyFund6: Math.max(0, annualExpenses) / 2,
      emergencyFund12: Math.max(0, annualExpenses),
      yearsToTarget: null, monthsToTarget: null, projectedAssets: null, totalContributions: null,
    }
  }

  const targetAssets = gap / rate
  const multiple = gap > 0 ? targetAssets / gap : 0
  const emergencyFund6 = annualExpenses / 2
  const emergencyFund12 = annualExpenses

  if (targetAssets <= currentAssets) {
    return {
      valid: true, gap, targetAssets, multiple, emergencyFund6, emergencyFund12,
      yearsToTarget: 0, monthsToTarget: 0, projectedAssets: currentAssets, totalContributions: 0,
    }
  }

  let assets = currentAssets
  let years = 0
  // 每年年末投入；收益按年复利。达到目标即停止。
  while (assets < targetAssets && years < MAX_YEARS) {
    assets = assets * (1 + ret) + annualContribution
    years += 1
  }
  const reached = assets >= targetAssets
  return {
    valid: true,
    gap,
    targetAssets,
    multiple,
    emergencyFund6,
    emergencyFund12,
    yearsToTarget: reached ? years : null,
    monthsToTarget: reached ? years * 12 : null,
    projectedAssets: assets,
    totalContributions: annualContribution * years,
  }
}

export interface DcaInput {
  /** 目标金额（万元） */
  targetAmount: number
  /** 当前已有资产（万元） */
  currentAssets: number
  /** 投资年限 */
  years: number
  /** 预期年化收益（%） */
  expectedReturnPct: number
}

export interface DcaResult {
  valid: boolean
  error?: string
  futureValueOfCurrent: number
  /** 每年需要新增投入（万元） */
  annualContribution: number
  /** 每月需要新增投入（万元） */
  monthlyContribution: number
  totalContributions: number
  /** 目标资产 - 当前资产 - 累计投入，反映复利贡献（万元） */
  growth: number
}

export function requiredDca(input: DcaInput): DcaResult {
  const { targetAmount, currentAssets, years, expectedReturnPct } = input
  const ret = expectedReturnPct / 100
  const empty: DcaResult = {
    valid: false, futureValueOfCurrent: 0, annualContribution: 0, monthlyContribution: 0,
    totalContributions: 0, growth: 0,
  }
  if (!(targetAmount > 0)) return { ...empty, error: '目标金额必须大于 0' }
  if (!(years > 0)) return { ...empty, error: '投资年限必须大于 0' }
  if (currentAssets < 0) return { ...empty, error: '当前资产不能为负数' }
  if (ret <= -1) return { ...empty, error: '预期收益不能低于 -100%' }

  const futureValueOfCurrent = currentAssets * Math.pow(1 + ret, years)
  const remaining = Math.max(0, targetAmount - futureValueOfCurrent)
  let annualContribution = 0
  if (remaining > 0) {
    annualContribution = Math.abs(ret) < 1e-9
      ? remaining / years
      : (remaining * ret) / (Math.pow(1 + ret, years) - 1)
  }
  const totalContributions = annualContribution * years
  return {
    valid: true,
    futureValueOfCurrent,
    annualContribution,
    monthlyContribution: annualContribution / 12,
    totalContributions,
    // 负收益时投入可能超过目标，保留负号让用户看到真实的复利影响；
    // 已有资产已经覆盖目标时无需再投入，增长贡献按 0 处理。
    growth: remaining > 0 ? targetAmount - currentAssets - totalContributions : 0,
  }
}

/** 书中第 6 章的储蓄率—工作年限示意表；不是本页计算出的精确预测。 */
export const SAVINGS_RATE_YEARS = [
  { rate: 5, years: 66 },
  { rate: 10, years: 51 },
  { rate: 20, years: 37 },
  { rate: 30, years: 28 },
  { rate: 40, years: 22 },
  { rate: 50, years: 17 },
  { rate: 60, years: 12.5 },
  { rate: 80, years: 5.5 },
] as const

export function nearestSavingsRate(rate: number): { rate: number; years: number } | null {
  if (!Number.isFinite(rate) || rate <= 0 || rate > 100) return null
  return SAVINGS_RATE_YEARS.reduce((best, item) =>
    Math.abs(item.rate - rate) < Math.abs(best.rate - rate) ? item : best,
  SAVINGS_RATE_YEARS[0])
}

/** 72 法则：翻倍年数 = 72 / 年增长率（%）。 */
export function ruleOf72(annualReturnPct: number): number | null {
  return annualReturnPct > 0 ? 72 / annualReturnPct : null
}
