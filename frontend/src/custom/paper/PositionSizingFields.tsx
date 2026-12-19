import { useMemo } from 'react'
import type { PositionSizingConfig, PositionSizingMode, PositionSizingTier } from './executionClient'

const input = 'mt-1 w-full rounded-btn border border-border bg-base px-2 py-1.5 text-xs outline-none focus:border-accent/50 disabled:opacity-50'

export const DEFAULT_SIZING_TIERS: PositionSizingTier[] = [
  { min_score: 0, multiplier: 0.2 },
  { min_score: 60, multiplier: 0.4 },
  { min_score: 70, multiplier: 0.6 },
  { min_score: 80, multiplier: 0.8 },
  { min_score: 90, multiplier: 1 },
]

export function defaultSizingConfig(): PositionSizingConfig {
  return { tiers: DEFAULT_SIZING_TIERS.map(tier => ({ ...tier })), missing_score: 'skip', risk_budget_pct: 1, max_position_pct: null }
}

export function sizingModeLabel(mode: PositionSizingMode | undefined) {
  switch (mode) {
    case 'score_tier': return '评分分档'
    case 'score_weight': return '评分加权'
    case 'risk_adjusted': return '风险调整'
    default: return '固定比例'
  }
}

interface Props {
  value: PositionSizingMode | 'inherit'
  config: PositionSizingConfig
  onChange: (value: PositionSizingMode | 'inherit', config: PositionSizingConfig) => void
  disabled?: boolean
  compact?: boolean
  allowInherit?: boolean
}

export function PositionSizingFields({ value, config, onChange, disabled = false, compact = false, allowInherit = false }: Props) {
  const tiers = config.tiers?.length ? config.tiers : DEFAULT_SIZING_TIERS
  const tierError = useMemo(() => {
    if (tiers.some(tier => !Number.isFinite(tier.min_score) || tier.min_score < 0 || tier.min_score > 100
      || !Number.isFinite(tier.multiplier) || tier.multiplier < 0 || tier.multiplier > 1)) return '评分门槛须为 0–100，仓位系数须为 0–1。'
    if (tiers.some((tier, index) => index > 0 && tier.min_score <= tiers[index - 1].min_score)) return '评分门槛需从低到高且不能重复。'
    if (tiers.some((tier, index) => index > 0 && tier.multiplier < tiers[index - 1].multiplier)) return '评分越高，仓位系数不能降低。'
    return ''
  }, [tiers])
  const updateConfig = (next: PositionSizingConfig) => onChange(value, next)
  const updateMode = (next: PositionSizingMode | 'inherit') => onChange(next, config)
  const labelCls = compact ? 'text-[10px] text-muted' : 'text-xs text-muted'

  return <div className="space-y-3 rounded-card border border-border bg-base/40 p-3">
    <label className={`block ${labelCls}`}>买入仓位模式
      <select aria-label="买入仓位模式" className={input} value={value} disabled={disabled} onChange={event => updateMode(event.target.value as PositionSizingMode | 'inherit')}>
        {allowInherit && <option value="inherit">沿用回测配置</option>}
        <option value="fixed">固定比例</option>
        <option value="score_tier">评分分档</option>
        <option value="score_weight">评分加权</option>
        <option value="risk_adjusted">风险调整</option>
      </select>
    </label>

    <p className="text-[11px] leading-relaxed text-muted">策略分数用于相对排序和仓位计算，不代表上涨概率。不同策略的分数口径可能不同，不宜直接横向比较。</p>
    {value === 'inherit' && <p className="text-[11px] leading-relaxed text-muted">保留回测候选或导入配置中的仓位设置。选择其他模式后才覆盖来源配置。</p>}
    {value === 'fixed' && <p className="text-[11px] leading-relaxed text-muted">沿用每笔权益比例，并受单票上限、账户敞口、可用资金和最大持仓数限制。</p>}
    {(value === 'score_tier' || value === 'risk_adjusted') && <div className="space-y-2">
      <p className="text-[11px] leading-relaxed text-muted">按策略评分对应的仓位系数缩放基准仓位，之后仍受策略及账户上限约束。</p>
      <div className="grid grid-cols-[1fr_1fr] gap-x-3 gap-y-2">
        {tiers.map((tier, index) => <div key={index} className="grid grid-cols-2 gap-2">
          <label className={labelCls}>评分至少
            <input aria-label={`评分档位${index + 1}门槛`} className={input} type="number" min="0" max="100" step="1" value={tier.min_score} disabled={disabled}
              onChange={event => updateConfig({ ...config, tiers: tiers.map((row, i) => i === index ? { ...row, min_score: Number(event.target.value) } : row) })} />
          </label>
          <label className={labelCls}>仓位系数
            <input aria-label={`评分档位${index + 1}系数`} className={input} type="number" min="0" max="1" step="0.05" value={tier.multiplier} disabled={disabled}
              onChange={event => updateConfig({ ...config, tiers: tiers.map((row, i) => i === index ? { ...row, multiplier: Number(event.target.value) } : row) })} />
          </label>
        </div>)}
      </div>
      {tierError && <p role="alert" className="text-[11px] text-danger">{tierError}</p>}
    </div>}
    {value === 'score_weight' && <div className="space-y-2">
      <p className="text-[11px] leading-relaxed text-muted">同一评估批次按候选评分比例分配当次可用预算。高分候选可超过基准仓位，仍受策略上限约束。</p>
      <label className={`block ${labelCls}`}>单票最高仓位（权益 %，可选）
        <input aria-label="单票最高仓位" className={input} type="number" min="0.01" max="100" step="0.5" placeholder="默认基准仓位" value={config.max_position_pct ?? ''} disabled={disabled}
          onChange={event => updateConfig({ ...config, max_position_pct: event.target.value === '' ? null : Number(event.target.value) })} />
      </label>
    </div>}
    {value === 'risk_adjusted' && <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      <label className={labelCls}>单笔风险预算（权益 %）
        <input aria-label="单笔风险预算" className={input} type="number" min="0.01" max="10" step="0.1" value={config.risk_budget_pct ?? 1} disabled={disabled}
          onChange={event => updateConfig({ ...config, risk_budget_pct: Number(event.target.value) })} />
      </label>
      <label className={labelCls}>单票最高仓位（权益 %，可选）
        <input aria-label="单票最高仓位" className={input} type="number" min="0.01" max="100" step="0.5" placeholder="默认基准仓位" value={config.max_position_pct ?? ''} disabled={disabled}
          onChange={event => updateConfig({ ...config, max_position_pct: event.target.value === '' ? null : Number(event.target.value) })} />
      </label>
      <p className="text-[11px] leading-relaxed text-muted sm:col-span-2">按权益风险预算与策略止损距离估算仓位。没有可用止损距离时始终跳过买入。</p>
    </div>}

    {value !== 'fixed' && value !== 'inherit' && <label className={`block ${labelCls}`}>评分缺失时
      <select aria-label="评分缺失处理" className={input} value={config.missing_score ?? 'skip'} disabled={disabled}
        onChange={event => updateConfig({ ...config, missing_score: event.target.value as 'fixed' | 'skip' })}>
        <option value="skip">跳过买入</option>
        <option value="fixed">改用固定比例</option>
      </select>
    </label>}
  </div>
}
