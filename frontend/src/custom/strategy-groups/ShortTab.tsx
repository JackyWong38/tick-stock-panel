import { Calculator, ClipboardList, ListChecks } from 'lucide-react'
import { Callout, ChecklistSection, DataTable, Field, RuleCard, SectionCard, Stat } from './components'
import {
  SHORT_CHECKLISTS,
  SHORT_EXECUTION,
  SHORT_LIMITATIONS,
  SHORT_MATRIX,
  SHORT_RULES,
} from './data'
import { positionSize } from './calculators'
import { fmt, num, pct } from './format'
import { usePersistedState } from './usePersistedState'

interface PositionForm {
  capital: string
  riskPct: string
  entry: string
  stop: string
  target: string
}

const POSITION_DEFAULTS: PositionForm = {
  capital: '100000',
  riskPct: '2.5',
  entry: '20',
  stop: '19',
  target: '22',
}

export function ShortTab() {
  const [form, setForm] = usePersistedState<PositionForm>('short-position', POSITION_DEFAULTS)
  const update = (key: keyof PositionForm) => (value: string) => setForm(prev => ({ ...prev, [key]: value }))
  const result = positionSize({
    capital: num(form.capital),
    riskPct: num(form.riskPct),
    entry: num(form.entry),
    stop: num(form.stop),
    target: form.target.trim() === '' ? null : num(form.target),
  })
  const actualRisk = result.shares * result.riskPerShare

  return (
    <div className="space-y-4">
      <Callout tone="info" title="A 股适配提示">
        A 股股票 T+1，日内战术只适用于可 T+0 品种（部分 ETF、可转债、期货）。书中 1/16、1/8 的报价缓冲需换成 0.01 元或按波动率换算；二级报价、ECN、TICK/TRIN/NLS 是美股语境，不能直接照搬。
        规则卡以书中原文与文档提炼为主；A 股适配与时序换算为实施建议。
      </Callout>

      <SectionCard
        title={<span className="flex items-center gap-2"><Calculator className="h-4 w-4 text-accent" aria-hidden="true" />仓位 / 止损计算器</span>}
        subtitle="按“买入价 − 止损价”计算每股风险，再反推 A 股 100 股整手仓位。仅做风险算术，不读取行情。"
      >
        <div className="grid gap-3 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="账户资金" value={form.capital} onChange={update('capital')} unit="元" min="0" />
            <Field label="单笔风险" value={form.riskPct} onChange={update('riskPct')} unit="%" step="0.1" min="0" hint="书中上限 3%；保守可设 2%–2.5%" />
            <Field label="买入价" value={form.entry} onChange={update('entry')} unit="元" step="0.01" min="0" />
            <Field label="止损价" value={form.stop} onChange={update('stop')} unit="元" step="0.01" min="0" hint="做多必须低于买入价" />
            <Field label="目标价（可选）" value={form.target} onChange={update('target')} unit="元" step="0.01" min="0" />
            <div className="flex items-end">
              <div className="w-full rounded-btn border border-border/70 bg-elevated/40 px-3 py-2 text-[10px] leading-relaxed text-muted">
                未计佣金、印花税、滑点与涨跌停无法成交；按 A 股主板 100 股整手向下取整，科创板等最小 200 股规则未单独区分。
              </div>
            </div>
          </div>
          <div className="space-y-2">
            {result.errors.length > 0 && (
              <Callout tone="danger" title="无法计算">
                <ul className="list-disc space-y-0.5 pl-4">{result.errors.map(error => <li key={error}>{error}</li>)}</ul>
              </Callout>
            )}
            {result.warnings.length > 0 && (
              <Callout tone="warn" title="检查">
                <ul className="list-disc space-y-0.5 pl-4">{result.warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>
              </Callout>
            )}
            {result.errors.length === 0 && (
              <div className="grid grid-cols-2 gap-2">
                <Stat label="每股风险" value={`${fmt(result.riskPerShare)} 元`} hint={`止损距离 ${pct(result.stopPct)}`} />
                <Stat label="风险预算（上限）" value={`${fmt(result.riskAmount)} 元`} accent hint="资金 × 风险比例" />
                <Stat label="实际风险（整手后）" value={`${fmt(actualRisk)} 元`} hint={actualRisk <= result.riskAmount ? '≤ 风险预算' : undefined} />
                <Stat label="可买股数" value={`${fmt(result.shares, 0)} 股`} hint="100 股整手" />
                <Stat label="仓位市值" value={`${fmt(result.positionValue)} 元`} hint={`占资金 ${pct(result.positionPct)}`} />
                <Stat label="目标盈利" value={result.targetProfit == null ? '—' : `${fmt(result.targetProfit)} 元`} />
                <Stat
                  label="盈亏比"
                  value={result.rewardRisk == null ? '—' : `${fmt(result.rewardRisk)} : 1`}
                  accent={result.rewardRisk != null && result.rewardRisk >= 2}
                  hint="书中示例 2:1，不是硬性门槛"
                />
              </div>
            )}
          </div>
        </div>
      </SectionCard>

      <SectionCard
        title={<span className="flex items-center gap-2"><ListChecks className="h-4 w-4 text-accent" aria-hidden="true" />核心子策略</span>}
        subtitle="按“逻辑—规则—参数—失效条件—出处”组织；完整 50+ 条子策略见原始文档。"
      >
        <div className="grid gap-3 lg:grid-cols-2">
          {SHORT_RULES.map(rule => <RuleCard key={rule.id} rule={rule} />)}
        </div>
      </SectionCard>

      <SectionCard
        title="交易执行流程"
        subtitle="书中原文 + A 股实施建议；时间窗按北京时间理解，不改变原文的交易逻辑。"
      >
        <div className="space-y-2">
          {SHORT_EXECUTION.map(phase => (
            <div key={phase.phase} className="rounded-card border border-border bg-base/40 p-3">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h3 className="text-sm font-semibold text-foreground">{phase.phase}</h3>
                <span className="font-mono text-[10px] text-muted">{phase.window}</span>
              </div>
              <ul className="mt-2 space-y-1">
                {phase.actions.map(action => (
                  <li key={action} className="flex items-start gap-1.5 text-xs leading-relaxed text-secondary">
                    <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-muted" aria-hidden="true" />
                    <span>{action}</span>
                  </li>
                ))}
              </ul>
              {phase.ashare && (
                <p className="mt-2 border-t border-border/70 pt-2 text-[11px] leading-relaxed text-accent">
                  A 股：{phase.ashare}
                </p>
              )}
            </div>
          ))}
        </div>
      </SectionCard>

      <SectionCard
        title="市况—策略选择矩阵"
        subtitle="编者把书中的内部指标、均线与形态工具组合成选择表；原文没有以矩阵形式给出。"
      >
        <DataTable
          rows={SHORT_MATRIX}
          rowKey={row => row.condition}
          rowClassName={row => row.condition.startsWith('极端') ? 'bg-warning/5' : undefined}
          columns={[
            { label: '市况', render: row => <span className="font-medium text-foreground">{row.condition}</span> },
            { label: '识别依据（书中）', render: row => <span>{row.signals}</span> },
            { label: '首选子策略', render: row => <span className="text-accent">{row.preferred}</span> },
            { label: '降低 / 禁用', render: row => <span className="text-muted">{row.avoid}</span> },
          ]}
          caption="短线市况策略矩阵"
        />
      </SectionCard>

      <SectionCard
        title={<span className="flex items-center gap-2"><ClipboardList className="h-4 w-4 text-accent" aria-hidden="true" />交易者自检清单</span>}
        subtitle="勾选状态只保存在本机浏览器；换设备或清缓存后不会同步。"
      >
        <div className="grid gap-3 lg:grid-cols-2">
          {SHORT_CHECKLISTS.map(section => <ChecklistSection key={section.id} section={section} />)}
        </div>
      </SectionCard>

      <Callout tone="warn" title="局限性与时代差异">
        <ul className="list-disc space-y-1 pl-4">
          {SHORT_LIMITATIONS.map(item => <li key={item}>{item}</li>)}
        </ul>
      </Callout>
    </div>
  )
}
