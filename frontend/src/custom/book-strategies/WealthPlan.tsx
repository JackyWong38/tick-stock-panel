import { useEffect, useState } from 'react'
import {
  ASSET_KEYS,
  calculateFinancialIndependence,
  calculateMonthlyDca,
  calculateRebalance,
  type AssetKey,
} from './wealthMath'

const STORAGE_KEY = 'tick-stock-panel.book-strategies.wealth-plan.v1'
const assetLabels: Record<AssetKey, string> = { stocks: '股票基金', bonds: '债券', cash: '现金' }

interface WealthPlanSettings {
  rebalance: {
    current: Record<AssetKey, string>
    target: Record<AssetKey, string>
  }
  dca: { monthlyContribution: string; years: string; annualReturnPercent: string }
  freedom: {
    monthlyExpenses: string
    monthlyPassiveIncome: string
    currentInvestableAssets: string
    withdrawalRatePercent: string
    reserveMonths: string
  }
}

// Keep failed local saves available across tab switches while this app session is alive.
let sessionFallback: WealthPlanSettings | null = null

const defaultSettings: WealthPlanSettings = {
  rebalance: {
    current: { stocks: '', bonds: '', cash: '' },
    // A clearly marked, editable 80/20 book example; no balances are prefilled.
    target: { stocks: '80', bonds: '20', cash: '0' },
  },
  dca: { monthlyContribution: '', years: '', annualReturnPercent: '' },
  freedom: {
    monthlyExpenses: '',
    monthlyPassiveIncome: '',
    currentInvestableAssets: '',
    withdrawalRatePercent: '4',
    reserveMonths: '6',
  },
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value != null && typeof value === 'object' && !Array.isArray(value)
}

function savedString(value: unknown, fallback: string): string {
  return typeof value === 'string' ? value : fallback
}

function savedAssets(value: unknown, fallback: Record<AssetKey, string>): Record<AssetKey, string> {
  const candidate = isRecord(value) ? value : {}
  return Object.fromEntries(ASSET_KEYS.map(key => [key, savedString(candidate[key], fallback[key])])) as Record<AssetKey, string>
}

function loadSettings(): WealthPlanSettings {
  if (sessionFallback) return sessionFallback
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY)
    if (!stored) return defaultSettings
    const saved: unknown = JSON.parse(stored)
    if (!isRecord(saved)) return defaultSettings
    const rebalance = isRecord(saved.rebalance) ? saved.rebalance : {}
    const dca = isRecord(saved.dca) ? saved.dca : {}
    const freedom = isRecord(saved.freedom) ? saved.freedom : {}
    return {
      rebalance: {
        current: savedAssets(rebalance.current, defaultSettings.rebalance.current),
        target: savedAssets(rebalance.target, defaultSettings.rebalance.target),
      },
      dca: {
        monthlyContribution: savedString(dca.monthlyContribution, defaultSettings.dca.monthlyContribution),
        years: savedString(dca.years, defaultSettings.dca.years),
        annualReturnPercent: savedString(dca.annualReturnPercent, defaultSettings.dca.annualReturnPercent),
      },
      freedom: {
        monthlyExpenses: savedString(freedom.monthlyExpenses, defaultSettings.freedom.monthlyExpenses),
        monthlyPassiveIncome: savedString(freedom.monthlyPassiveIncome, defaultSettings.freedom.monthlyPassiveIncome),
        currentInvestableAssets: savedString(freedom.currentInvestableAssets, defaultSettings.freedom.currentInvestableAssets),
        withdrawalRatePercent: savedString(freedom.withdrawalRatePercent, defaultSettings.freedom.withdrawalRatePercent),
        reserveMonths: savedString(freedom.reserveMonths, defaultSettings.freedom.reserveMonths),
      },
    }
  } catch {
    return defaultSettings
  }
}

function toNumber(value: string): number | null {
  if (value.trim() === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : Number.NaN
}

function formatAmount(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(value)
}

function formatSignedAmount(value: number): string {
  if (Math.abs(value) < 1e-8) return formatAmount(0)
  return `${value > 0 ? '+' : '−'}${formatAmount(Math.abs(value))}`
}

function NumberField({
  id,
  label,
  value,
  onChange,
  placeholder = '留空表示未填写',
  min = 0,
  max,
  step = 'any',
}: {
  id: string
  label: string
  value: string
  onChange: (value: string) => void
  placeholder?: string
  min?: number
  max?: number
  step?: number | 'any'
}) {
  return <label htmlFor={id} className="grid min-w-0 gap-1 text-xs text-muted">
    <span>{label}</span>
    <input
      id={id}
      type="number"
      inputMode="decimal"
      min={min}
      max={max}
      step={step}
      value={value}
      placeholder={placeholder}
      onChange={event => onChange(event.target.value)}
      className="h-9 w-full min-w-0 rounded-btn border border-border bg-base px-2.5 text-sm text-foreground placeholder:text-muted/70 focus:border-accent focus:outline-none"
    />
  </label>
}

function Metric({ label, value, detail }: { label: string; value: string; detail?: string }) {
  return <div className="min-w-0 rounded-btn border border-border bg-base p-3">
    <p className="text-xs text-muted">{label}</p>
    <p className="mt-1 break-words font-mono text-base font-semibold text-foreground">{value}</p>
    {detail && <p className="mt-1 text-[11px] leading-relaxed text-muted">{detail}</p>}
  </div>
}

function parseAssetAmounts(values: Record<AssetKey, string>) {
  return Object.fromEntries(ASSET_KEYS.map(key => [key, toNumber(values[key])])) as Record<AssetKey, number | null>
}

export function WealthPlan() {
  const [settings, setSettings] = useState<WealthPlanSettings>(loadSettings)
  const [storageError, setStorageError] = useState(false)

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(settings))
      sessionFallback = null
      setStorageError(false)
    } catch {
      sessionFallback = settings
      setStorageError(true)
    }
  }, [settings])

  const patch = <K extends keyof WealthPlanSettings>(section: K, values: Partial<WealthPlanSettings[K]>) => {
    setSettings(current => ({ ...current, [section]: { ...current[section], ...values } }))
  }
  const currentAmounts = parseAssetAmounts(settings.rebalance.current)
  const targetPercentages = parseAssetAmounts(settings.rebalance.target)
  const targetSum = ASSET_KEYS.every(key => targetPercentages[key] != null && Number.isFinite(targetPercentages[key]))
    ? ASSET_KEYS.reduce((sum, key) => sum + (targetPercentages[key] as number), 0)
    : null
  const rebalanceHasInvalidNumber = [...ASSET_KEYS.map(key => currentAmounts[key]), ...ASSET_KEYS.map(key => targetPercentages[key])]
    .some(value => value != null && (!Number.isFinite(value) || value < 0))
  const rebalance = calculateRebalance(currentAmounts, targetPercentages)

  const monthlyContribution = toNumber(settings.dca.monthlyContribution)
  const dcaYears = toNumber(settings.dca.years)
  const annualReturnPercent = toNumber(settings.dca.annualReturnPercent)
  const dca = calculateMonthlyDca({ monthlyContribution, years: dcaYears, annualReturnPercent })
  const dcaHasNegativeContribution = monthlyContribution != null && monthlyContribution < 0
  const dcaHasInvalidYears = dcaYears != null && (!Number.isFinite(dcaYears) || !Number.isInteger(dcaYears) || dcaYears < 1 || dcaYears > 100)
  const dcaHasInvalidRate = annualReturnPercent != null && (!Number.isFinite(annualReturnPercent) || annualReturnPercent < -100)

  const monthlyExpenses = toNumber(settings.freedom.monthlyExpenses)
  const monthlyPassiveIncome = toNumber(settings.freedom.monthlyPassiveIncome)
  const currentInvestableAssets = toNumber(settings.freedom.currentInvestableAssets)
  const withdrawalRatePercent = toNumber(settings.freedom.withdrawalRatePercent)
  const reserveMonths = toNumber(settings.freedom.reserveMonths)
  const freedom = calculateFinancialIndependence({
    monthlyExpenses,
    monthlyPassiveIncome,
    currentInvestableAssets,
    withdrawalRatePercent,
    reserveMonths,
  })
  const freedomHasNegativeAmount = [monthlyExpenses, monthlyPassiveIncome, currentInvestableAssets, reserveMonths]
    .some(value => value != null && (!Number.isFinite(value) || value < 0))
  const freedomHasInvalidWithdrawalRate = withdrawalRatePercent != null
    && (!Number.isFinite(withdrawalRatePercent) || withdrawalRatePercent <= 0 || withdrawalRatePercent > 100)
  const freedomHasInvalidReserveMonths = reserveMonths != null && reserveMonths > 1200

  return <div className="space-y-4">
    {storageError && <p role="alert" className="rounded-btn border border-danger/30 bg-danger/5 p-3 text-xs leading-relaxed text-danger">
      浏览器未能保存财富规划输入。当前内容暂存在此应用会话中，切换标签后仍可恢复；刷新或关闭页面后可能无法恢复。
    </p>}
    <section className="rounded-card border border-border bg-surface p-4 sm:p-5" aria-labelledby="wealth-rebalance-title">
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 id="wealth-rebalance-title" className="font-semibold text-foreground">配置与年度再平衡</h2>
          <p className="mt-1 text-xs leading-relaxed text-muted">输入同一币种下的当前金额和目标比例，差额为目标金额减当前金额。</p>
        </div>
        <span className="rounded-full bg-accent/10 px-2.5 py-1 text-[11px] font-medium text-accent">仅计算，不下单</span>
      </header>
      <p className="mt-3 rounded-btn bg-base p-3 text-xs leading-relaxed text-secondary">
        初值采用书中80/20配置示例：股票基金80%、债券20%、现金0%；比例可修改。书中提到的年底再平衡来自特定回测设定，实际复核频率由你自行决定。
      </p>
      <div className="mt-3 space-y-2">
        {ASSET_KEYS.map(key => <div key={key} className="grid grid-cols-2 items-end gap-3 rounded-btn border border-border p-3 sm:grid-cols-[minmax(0,1fr)_minmax(140px,0.8fr)_minmax(180px,1fr)]">
          <p className="col-span-2 pb-0.5 text-sm font-medium text-foreground sm:col-span-1">{assetLabels[key]}</p>
          <NumberField
            id={`wealth-target-${key}`}
            label="目标比例（%）"
            min={0}
            max={100}
            value={settings.rebalance.target[key]}
            onChange={value => patch('rebalance', { target: { ...settings.rebalance.target, [key]: value } })}
          />
          <NumberField
            id={`wealth-current-${key}`}
            label="当前金额"
            value={settings.rebalance.current[key]}
            onChange={value => patch('rebalance', { current: { ...settings.rebalance.current, [key]: value } })}
          />
        </div>)}
      </div>
      {targetSum != null && <p className={`mt-2 text-xs ${Math.abs(targetSum - 100) < 1e-8 ? 'text-emerald-600' : 'text-danger'}`}>
        目标比例合计 {formatAmount(targetSum)}%{Math.abs(targetSum - 100) < 1e-8 ? ' · 合计为100%' : ' · 需合计为100%'}
      </p>}
      {rebalanceHasInvalidNumber && <p role="alert" className="mt-2 text-xs text-danger">金额和目标比例不能为负数，且必须是有限数字；0可以填写。</p>}
      {!rebalance && <p className="mt-2 text-xs leading-relaxed text-muted">填完三类当前金额（可填0）且目标比例合计为100%后显示差额。空白金额不会按0处理。</p>}
      {rebalance && <>
        <div className="mt-3 grid gap-2 sm:grid-cols-3">
          {ASSET_KEYS.map(key => {
            const change = rebalance.changes[key]
            const action = change > 1e-8 ? '目标需增加' : change < -1e-8 ? '目标需减少' : '无需调整'
            return <Metric key={key} label={`${assetLabels[key]} · ${action}`} value={formatSignedAmount(change)} detail={`目标金额 ${formatAmount(rebalance.targetAmounts[key])}`} />
          })}
        </div>
        <p className="mt-2 text-xs text-secondary">资产合计 {formatAmount(rebalance.total)} · 调整净额 {formatSignedAmount(rebalance.netChange)}（差额合计应为0）</p>
      </>}
    </section>

    <section className="rounded-card border border-border bg-surface p-4 sm:p-5" aria-labelledby="wealth-dca-title">
      <header>
        <h2 id="wealth-dca-title" className="font-semibold text-foreground">月定投情景</h2>
        <p className="mt-1 text-xs leading-relaxed text-muted">假设每月月末投入，按你填写的有效年化收益率折算月收益；不含费率、税费和通胀。</p>
      </header>
      <div className="mt-3 grid gap-3 sm:grid-cols-3">
        <NumberField id="wealth-dca-monthly" label="每月投入金额" value={settings.dca.monthlyContribution} onChange={value => patch('dca', { monthlyContribution: value })} />
        <NumberField id="wealth-dca-years" label="投资年数" min={1} max={100} step={1} value={settings.dca.years} onChange={value => patch('dca', { years: value })} />
        <NumberField id="wealth-dca-rate" label="假设有效年化收益率（%）" min={-100} value={settings.dca.annualReturnPercent} onChange={value => patch('dca', { annualReturnPercent: value })} />
      </div>
      {dcaHasNegativeContribution && <p role="alert" className="mt-2 text-xs text-danger">每月投入金额不能为负数；0可以用于计算。</p>}
      {dcaHasInvalidYears && <p role="alert" className="mt-2 text-xs text-danger">投资年数需为1至100之间的整数。</p>}
      {dcaHasInvalidRate && <p role="alert" className="mt-2 text-xs text-danger">有效年化收益率需为有限数字，且不能低于−100%。</p>}
      {!dca && monthlyContribution != null && dcaYears != null && annualReturnPercent != null && !dcaHasNegativeContribution && !dcaHasInvalidYears && !dcaHasInvalidRate && <p role="alert" className="mt-2 text-xs text-danger">数值超出可计算范围，请检查投入金额或年化假设。</p>}
      {!dca && <p className="mt-2 text-xs text-muted">填入月投入、年数和年化假设后计算。收益率0%有效；空白项表示未填写。</p>}
      {dca && <div className="mt-3 grid gap-2 sm:grid-cols-3">
        <Metric label="投入月数" value={`${dca.months} 个月`} />
        <Metric label="累计投入本金" value={formatAmount(dca.totalContributions)} />
        <Metric label="假设期末金额" value={formatAmount(dca.projectedValue)} detail={`复利估算增额 ${formatAmount(dca.estimatedGrowth)}`} />
      </div>}
      <p className="mt-2 text-[11px] leading-relaxed text-muted">这是按固定月末投入和单一年化假设计算的数学情景，不是收益预测。负年化假设可用于压力情景，需高于−100%。</p>
    </section>

    <section className="rounded-card border border-border bg-surface p-4 sm:p-5" aria-labelledby="wealth-freedom-title">
      <header>
        <h2 id="wealth-freedom-title" className="font-semibold text-foreground">财务自由缺口与储备金</h2>
        <p className="mt-1 text-xs leading-relaxed text-muted">以每月开支减被动收入估算缺口，换算年度资金需求和目标投资资产。</p>
      </header>
      <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <NumberField id="wealth-monthly-expenses" label="家庭月开支" value={settings.freedom.monthlyExpenses} onChange={value => patch('freedom', { monthlyExpenses: value })} />
        <NumberField id="wealth-monthly-passive" label="月被动收入" value={settings.freedom.monthlyPassiveIncome} onChange={value => patch('freedom', { monthlyPassiveIncome: value })} />
        <NumberField id="wealth-current-assets" label="当前可投资资产" value={settings.freedom.currentInvestableAssets} onChange={value => patch('freedom', { currentInvestableAssets: value })} />
        <NumberField id="wealth-withdrawal-rate" label="年提取率（%）· 书中示例" min={0} max={100} value={settings.freedom.withdrawalRatePercent} onChange={value => patch('freedom', { withdrawalRatePercent: value })} />
        <NumberField id="wealth-reserve-months" label="储备金月数 · 书中示例" min={0} max={1200} value={settings.freedom.reserveMonths} onChange={value => patch('freedom', { reserveMonths: value })} />
      </div>
      {freedomHasNegativeAmount && <p role="alert" className="mt-2 text-xs text-danger">金额和储备月数不能为负数，且必须是有限数字；0可以填写。</p>}
      {freedomHasInvalidWithdrawalRate && <p role="alert" className="mt-2 text-xs text-danger">提取率需大于0%且不超过100%；4%只是可调整的书中示例。</p>}
      {freedomHasInvalidReserveMonths && <p role="alert" className="mt-2 text-xs text-danger">储备金月数最多填写1200个月。</p>}
      {!freedom && monthlyExpenses != null && monthlyPassiveIncome != null && withdrawalRatePercent != null && reserveMonths != null && !freedomHasNegativeAmount && !freedomHasInvalidWithdrawalRate && !freedomHasInvalidReserveMonths && <p role="alert" className="mt-2 text-xs text-danger">数值超出可计算范围，请检查输入金额。</p>}
      {!freedom && <p className="mt-2 text-xs text-muted">开支、被动收入、提取率和储备月数均需填写；没有被动收入时可填0。当前可投资资产留空时，只显示目标值，不计算资产缺口。</p>}
      {freedom && <>
        <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          <Metric label="月度资金缺口" value={formatAmount(freedom.monthlyGap)} />
          <Metric label="年度资金缺口" value={formatAmount(freedom.annualGap)} />
          <Metric label="目标投资资产" value={formatAmount(freedom.targetPortfolio)} detail={`按 ${formatAmount(withdrawalRatePercent)}% 年提取率估算`} />
          <Metric label="距离目标资产" value={freedom.portfolioShortfall == null ? '—' : formatAmount(freedom.portfolioShortfall)} detail={freedom.portfolioShortfall == null ? '填写当前可投资资产后计算' : '目标减当前，不低于0'} />
          {freedom.portfolioSurplus != null && freedom.portfolioSurplus > 0 && <Metric label="超过目标资产" value={formatAmount(freedom.portfolioSurplus)} />}
          <Metric label="储备金目标" value={formatAmount(freedom.reserveTarget)} detail={`按月开支 × ${formatAmount(reserveMonths)}个月，单独估算`} />
        </div>
      </>}
      <p className="mt-2 text-[11px] leading-relaxed text-muted">4%提取率与6个月储备金月数预填为书中示例，可按需调整。4%法则依赖历史研究假设，不保证未来结果；本工具不处理税费、通胀、市场波动或个人制度差异。储备金目标不从投资资产中扣减。</p>
    </section>
  </div>
}
