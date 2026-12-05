import { describe, expect, it } from 'vitest'
import {
  financialFreedom,
  nearestSavingsRate,
  positionSize,
  requiredDca,
  ruleOf72,
} from './calculators'

describe('positionSize', () => {
  it('按单笔 2.5% 风险与 100 股整手计算仓位', () => {
    const result = positionSize({ capital: 100_000, riskPct: 2.5, entry: 20, stop: 19, target: 22 })
    expect(result.valid).toBe(true)
    expect(result.riskPerShare).toBe(1)
    expect(result.stopPct).toBeCloseTo(5, 6)
    expect(result.riskAmount).toBe(2_500)
    expect(result.rawShares).toBe(2_500)
    expect(result.shares).toBe(2_500)
    expect(result.positionValue).toBe(50_000)
    expect(result.positionPct).toBeCloseTo(50, 6)
    expect(result.targetProfit).toBe(5_000)
    expect(result.rewardRisk).toBeCloseTo(2, 6)
    expect(result.warnings).toEqual([])
  })

  it('触及 3% 时按书中“少于 3%”的表述给出警告', () => {
    const result = positionSize({ capital: 100_000, riskPct: 3, entry: 20, stop: 19 })
    expect(result.warnings.join('')).toContain('少于 3%')
  })

  it('按 A 股 100 股整手向下取整', () => {
    const result = positionSize({ capital: 100_000, riskPct: 1, entry: 33.33, stop: 32.5 })
    expect(result.valid).toBe(true)
    expect(result.shares).toBe(1_200)
    expect(result.positionValue).toBeCloseTo(39_996, 6)
  })

  it('止损不低于买入价时拒绝计算', () => {
    const result = positionSize({ capital: 100_000, riskPct: 3, entry: 20, stop: 20 })
    expect(result.valid).toBe(false)
    expect(result.errors.join('')).toContain('止损价必须低于买入价')
  })

  it('超过 3% 风险、目标价低于买入价与仓位超资金都会给出警告', () => {
    const result = positionSize({ capital: 10_000, riskPct: 5, entry: 100, stop: 99.5, target: 99 })
    expect(result.warnings.join('')).toContain('3%')
    expect(result.warnings.join('')).toContain('目标价应高于买入价')
    expect(result.warnings.join('')).toContain('超过账户资金')
  })

  it('风险预算不足一手时不返回股数', () => {
    const result = positionSize({ capital: 1_000, riskPct: 1, entry: 100, stop: 99 })
    expect(result.shares).toBe(0)
    expect(result.warnings.join('')).toContain('不足一手')
  })

  it('恰好整手时消除浮点误差', () => {
    expect(positionSize({ capital: 10_000, riskPct: 0.1, entry: 1, stop: 0.99 }).shares).toBe(1_000)
    expect(positionSize({ capital: 30_000, riskPct: 0.5, entry: 5, stop: 4.97 }).shares).toBe(5_000)
    expect(positionSize({ capital: 1_000, riskPct: 0.1, entry: 1, stop: 0.99 }).shares).toBe(100)
  })

  it('非法资金、价格或风险比例返回错误', () => {
    const result = positionSize({ capital: 0, riskPct: 0, entry: 0, stop: 0 })
    expect(result.valid).toBe(false)
    expect(result.errors.length).toBeGreaterThanOrEqual(3)
  })

  it('止损距离超过 10% 时给出警告', () => {
    const result = positionSize({ capital: 100_000, riskPct: 1, entry: 100, stop: 80 })
    expect(result.warnings.join('')).toContain('10%')
  })
})

describe('financialFreedom', () => {
  it('用缺口除以取款率得到目标资产，并按年模拟达到时间', () => {
    const result = financialFreedom({
      annualExpenses: 10,
      passiveIncome: 3,
      withdrawalRatePct: 4,
      currentAssets: 0,
      annualContribution: 10,
      expectedReturnPct: 0,
    })
    expect(result.valid).toBe(true)
    expect(result.gap).toBe(7)
    expect(result.targetAssets).toBe(175)
    expect(result.multiple).toBe(25)
    expect(result.emergencyFund6).toBe(5)
    expect(result.emergencyFund12).toBe(10)
    expect(result.yearsToTarget).toBe(18)
    expect(result.monthsToTarget).toBe(216)
    expect(result.totalContributions).toBe(180)
    expect(result.projectedAssets).toBe(180)
  })

  it('已有资产计入目标进度', () => {
    const result = financialFreedom({
      annualExpenses: 10,
      passiveIncome: 3,
      withdrawalRatePct: 4,
      currentAssets: 100,
      annualContribution: 10,
      expectedReturnPct: 0,
    })
    expect(result.yearsToTarget).toBe(8)
  })

  it('正收益按年复利缩短达成时间', () => {
    const result = financialFreedom({
      annualExpenses: 10,
      passiveIncome: 3,
      withdrawalRatePct: 4,
      currentAssets: 100,
      annualContribution: 10,
      expectedReturnPct: 8,
    })
    expect(result.yearsToTarget).toBe(4)
    expect(result.totalContributions).toBe(40)
    expect(result.projectedAssets).toBeCloseTo(181.110016, 6)
  })

  it('目标不可达时返回 null 而不是伪造年限', () => {
    const result = financialFreedom({
      annualExpenses: 10,
      passiveIncome: 0,
      withdrawalRatePct: 4,
      currentAssets: 0,
      annualContribution: 0,
      expectedReturnPct: 0,
    })
    expect(result.valid).toBe(true)
    expect(result.yearsToTarget).toBeNull()
    expect(result.monthsToTarget).toBeNull()
  })

  it('被动收入覆盖开支时视为已达成', () => {
    const result = financialFreedom({
      annualExpenses: 10,
      passiveIncome: 12,
      withdrawalRatePct: 4,
      currentAssets: 5,
      annualContribution: 0,
      expectedReturnPct: 8,
    })
    expect(result.valid).toBe(true)
    expect(result.gap).toBe(0)
    expect(result.targetAssets).toBe(0)
    expect(result.yearsToTarget).toBe(0)
  })

  it('取款率为 0 或输入为负时拒绝计算', () => {
    expect(financialFreedom({
      annualExpenses: 10, passiveIncome: 0, withdrawalRatePct: 0,
      currentAssets: 0, annualContribution: 1, expectedReturnPct: 8,
    }).valid).toBe(false)
    expect(financialFreedom({
      annualExpenses: -1, passiveIncome: 0, withdrawalRatePct: 4,
      currentAssets: 0, annualContribution: 1, expectedReturnPct: 8,
    }).valid).toBe(false)
  })
})

describe('requiredDca', () => {
  it('零收益下按剩余目标均摊到每年与每月', () => {
    const result = requiredDca({ targetAmount: 100, currentAssets: 0, years: 10, expectedReturnPct: 0 })
    expect(result.valid).toBe(true)
    expect(result.annualContribution).toBeCloseTo(10, 6)
    expect(result.monthlyContribution).toBeCloseTo(10 / 12, 6)
    expect(result.totalContributions).toBeCloseTo(100, 6)
    expect(result.growth).toBeCloseTo(0, 6)
  })

  it('按年复利计算定投金额', () => {
    const result = requiredDca({ targetAmount: 100, currentAssets: 0, years: 20, expectedReturnPct: 10 })
    expect(result.valid).toBe(true)
    expect(result.annualContribution).toBeCloseTo(1.74596, 4)
    expect(result.monthlyContribution).toBeCloseTo(0.1455, 4)
  })

  it('已有资产超过目标时新增投入为 0', () => {
    const result = requiredDca({ targetAmount: 50, currentAssets: 100, years: 10, expectedReturnPct: 5 })
    expect(result.valid).toBe(true)
    expect(result.annualContribution).toBe(0)
    expect(result.growth).toBe(0)
  })

  it('年限非法时拒绝计算', () => {
    expect(requiredDca({ targetAmount: 100, currentAssets: 0, years: 0, expectedReturnPct: 5 }).valid).toBe(false)
  })

  it('负收益时保留负的增长贡献，不伪装成 0', () => {
    const result = requiredDca({ targetAmount: 100, currentAssets: 0, years: 10, expectedReturnPct: -5 })
    expect(result.valid).toBe(true)
    expect(result.growth).toBeLessThan(0)
  })
})

describe('储蓄率参考与 72 法则', () => {
  it('匹配最接近的储蓄率档位', () => {
    expect(nearestSavingsRate(52)).toEqual({ rate: 50, years: 17 })
    expect(nearestSavingsRate(78)).toEqual({ rate: 80, years: 5.5 })
    expect(nearestSavingsRate(0)).toBeNull()
    expect(nearestSavingsRate(101)).toBeNull()
  })

  it('72 法则', () => {
    expect(ruleOf72(10)).toBeCloseTo(7.2, 6)
    expect(ruleOf72(0)).toBeNull()
    expect(ruleOf72(-5)).toBeNull()
  })
})
