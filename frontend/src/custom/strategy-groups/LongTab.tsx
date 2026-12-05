import { Calculator, CalendarRange, PiggyBank, TrendingUp } from 'lucide-react'
import { Callout, ChecklistSection, DataTable, Field, RuleCard, SectionCard, Stat } from './components'
import {
  LONG_CHECKLISTS,
  LONG_DCA_AGE,
  LONG_ESTRADA,
  LONG_LIFECYCLE,
  LONG_LIMITATIONS,
  LONG_PITFALLS,
  LONG_RULES,
} from './data'
import { financialFreedom, nearestSavingsRate, requiredDca, ruleOf72, SAVINGS_RATE_YEARS } from './calculators'
import { fmt, num, pct, wan, yearsText } from './format'
import { usePersistedState } from './usePersistedState'

interface FiForm {
  annualExpenses: string
  passiveIncome: string
  withdrawalRatePct: string
  currentAssets: string
  annualContribution: string
  expectedReturnPct: string
}

const FI_DEFAULTS: FiForm = {
  annualExpenses: '10',
  passiveIncome: '3',
  withdrawalRatePct: '4',
  currentAssets: '100',
  annualContribution: '10',
  expectedReturnPct: '8',
}

interface DcaForm {
  targetAmount: string
  currentAssets: string
  years: string
  expectedReturnPct: string
}

const DCA_DEFAULTS: DcaForm = {
  targetAmount: '1000',
  currentAssets: '100',
  years: '20',
  expectedReturnPct: '8',
}

export function LongTab() {
  const [fiForm, setFiForm] = usePersistedState<FiForm>('long-fi', FI_DEFAULTS)
  const [dcaForm, setDcaForm] = usePersistedState<DcaForm>('long-dca', DCA_DEFAULTS)
  const [savingsRate, setSavingsRate] = usePersistedState<string>('long-savings-rate', '50')

  const updateFi = (key: keyof FiForm) => (value: string) => setFiForm(prev => ({ ...prev, [key]: value }))
  const updateDca = (key: keyof DcaForm) => (value: string) => setDcaForm(prev => ({ ...prev, [key]: value }))

  const fi = financialFreedom({
    annualExpenses: num(fiForm.annualExpenses),
    passiveIncome: num(fiForm.passiveIncome),
    withdrawalRatePct: num(fiForm.withdrawalRatePct),
    currentAssets: num(fiForm.currentAssets),
    annualContribution: num(fiForm.annualContribution),
    expectedReturnPct: num(fiForm.expectedReturnPct),
  })
  const dca = requiredDca({
    targetAmount: num(dcaForm.targetAmount),
    currentAssets: num(dcaForm.currentAssets),
    years: num(dcaForm.years),
    expectedReturnPct: num(dcaForm.expectedReturnPct),
  })
  const nearest = nearestSavingsRate(num(savingsRate))
  const doubleYears = ruleOf72(num(fiForm.expectedReturnPct))

  return (
    <div className="space-y-4">
      <Callout tone="info" title="适用边界">
        这套体系建立在美国市场、税制与账户体系上。A 股可以复用“高储蓄率 + 宽基指数 + 定投 + 长期持有 + 4% 法则”的原则，但产品、税率、杠杆与账户规则需要按本地制度重做。规则卡为文档提炼；计算器与清单属实施建议，只做规划估算，不构成收益承诺。
      </Callout>

      <div className="grid gap-4 xl:grid-cols-2">
        <SectionCard
          title={<span className="flex items-center gap-2"><Calculator className="h-4 w-4 text-accent" aria-hidden="true" />财务自由测算</span>}
          subtitle="目标资产 = (年开支 − 年被动收入) ÷ 取款率；默认 4% 法则即缺口 ×25。金额单位：万元。"
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="年开支" value={fiForm.annualExpenses} onChange={updateFi('annualExpenses')} unit="万" min="0" />
            <Field label="年被动收入" value={fiForm.passiveIncome} onChange={updateFi('passiveIncome')} unit="万" min="0" />
            <Field label="取款率" value={fiForm.withdrawalRatePct} onChange={updateFi('withdrawalRatePct')} unit="%" step="0.1" min="0.1" max="20" hint="书中 4%" />
            <Field label="当前可投资资产" value={fiForm.currentAssets} onChange={updateFi('currentAssets')} unit="万" min="0" />
            <Field label="每年新增投入" value={fiForm.annualContribution} onChange={updateFi('annualContribution')} unit="万" min="0" />
            <Field label="预期年化收益" value={fiForm.expectedReturnPct} onChange={updateFi('expectedReturnPct')} unit="%" step="0.1" min="0" max="50" hint="3% 通胀下，4% 取款要求收益 >7%" />
          </div>
          <div className="mt-3 space-y-2">
            {!fi.valid && <Callout tone="danger" title="无法计算">{fi.error}</Callout>}
            {fi.valid && (
              <>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  <Stat label="年度缺口" value={wan(fi.gap)} />
                  <Stat label="目标资产" value={wan(fi.targetAssets)} accent hint={fi.gap > 0 ? `${fmt(fi.multiple)}× 缺口` : '被动收入已覆盖开支'} />
                  <Stat label="达成时间" value={yearsText(fi.yearsToTarget)} hint={fi.monthsToTarget == null ? undefined : `${fi.monthsToTarget} 个月`} />
                  <Stat label="6 / 12 个月紧急金" value={`${fmt(fi.emergencyFund6)} / ${fmt(fi.emergencyFund12)} 万`} />
                </div>
                {fi.yearsToTarget != null && fi.yearsToTarget > 0 && (
                  <p className="text-[11px] leading-relaxed text-muted">
                    按每年年末投入、年化 {fmt(num(fiForm.expectedReturnPct))}% 复利模拟：约 {fi.monthsToTarget} 个月达成，
                    累计新增投入 {wan(fi.totalContributions)}，达成时资产 {wan(fi.projectedAssets)}。
                  </p>
                )}
                {doubleYears != null && (
                  <p className="text-[11px] leading-relaxed text-muted">
                    72 法则：按当前预期收益，资产约 {fmt(doubleYears, 1)} 年翻倍。收益假设越高，越要留容错。
                  </p>
                )}
              </>
            )}
          </div>
        </SectionCard>

        <SectionCard
          title={<span className="flex items-center gap-2"><PiggyBank className="h-4 w-4 text-accent" aria-hidden="true" />定投目标测算</span>}
          subtitle="给定目标金额、年限与预期收益，反推每年/每月需要投入多少。金额单位：万元。"
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="目标金额" value={dcaForm.targetAmount} onChange={updateDca('targetAmount')} unit="万" min="0" />
            <Field label="当前已有资产" value={dcaForm.currentAssets} onChange={updateDca('currentAssets')} unit="万" min="0" />
            <Field label="投资年限" value={dcaForm.years} onChange={updateDca('years')} unit="年" step="1" min="0" />
            <Field label="预期年化收益" value={dcaForm.expectedReturnPct} onChange={updateDca('expectedReturnPct')} unit="%" step="0.1" min="0" max="50" />
          </div>
          <div className="mt-3 space-y-2">
            {!dca.valid && <Callout tone="danger" title="无法计算">{dca.error}</Callout>}
            {dca.valid && (
              <>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  <Stat label="每年新增投入" value={wan(dca.annualContribution)} accent />
                  <Stat label="每月新增投入" value={wan(dca.monthlyContribution)} />
                  <Stat label="当前资产终值" value={wan(dca.futureValueOfCurrent)} />
                  <Stat label="累计新增投入" value={wan(dca.totalContributions)} hint={`增长贡献约 ${wan(dca.growth)}`} />
                </div>
                <p className="text-[11px] leading-relaxed text-muted">
                  按每年年末投入、年复利计算；实际定投按月/按现金流执行，结果会有差异。书中按年龄的百万美元年投入表见下方参考。
                </p>
              </>
            )}
          </div>
        </SectionCard>
      </div>

      <SectionCard
        title={<span className="flex items-center gap-2"><CalendarRange className="h-4 w-4 text-accent" aria-hidden="true" />储蓄率—工作年限示意</span>}
        subtitle="书中第 6 章示意表：储蓄率越高，达到财务自由所需工作年限越短；实际受收益率、通胀与开支变化影响。"
      >
        <div className="grid gap-3 sm:grid-cols-[minmax(0,12rem)_minmax(0,1fr)] sm:items-start">
          <Field label="你的储蓄率" value={savingsRate} onChange={setSavingsRate} unit="%" min="0" max="100" hint={nearest ? `最接近书中档位：${nearest.rate}% → ${nearest.years} 年` : '输入 0–100'} />
          <DataTable
            rows={[...SAVINGS_RATE_YEARS]}
            rowKey={row => row.rate}
            rowClassName={row => row.rate === nearest?.rate ? 'bg-accent/10' : undefined}
            columns={[
              { label: '储蓄率', render: row => <span className="font-mono">{row.rate}%</span> },
              { label: '示意工作年限', render: row => <span className={row.rate === nearest?.rate ? 'font-medium text-accent' : undefined}>{row.years} 年</span> },
              { label: '说明', render: row => <span className="text-muted">{row.rate >= 50 ? '高储蓄率显著缩短年限' : row.rate >= 30 ? '常见目标区间' : '需要更长工作年限'}</span> },
            ]}
            caption="储蓄率与工作年限示意表"
          />
        </div>
      </SectionCard>

      <SectionCard
        title="资产配置参考：Estrada 30 年退休窗口"
        subtitle="起始 100 万美元，每年初取 4%，年底再平衡；86 个 30 年窗口，剩余资产单位万美元。失败率低于 5% 视为可接受。"
      >
        <DataTable
          rows={LONG_ESTRADA}
          rowKey={row => `${row.stocks}/${row.bonds}`}
          rowClassName={row => row.stocks === 90 || row.stocks === 80 ? 'bg-accent/5' : undefined}
          columns={[
            { label: '股 / 债', render: row => <span className="font-mono font-medium text-foreground">{row.stocks}/{row.bonds}</span> },
            { label: '30 年失败率', render: row => <span className={row.failure >= 5 ? 'text-warning' : row.failure === 0 ? 'text-accent' : undefined}>{pct(row.failure)}</span> },
            { label: '平均剩余', render: row => <span>{fmt(row.average, 0)} 万</span> },
            { label: '较好 10%', render: row => <span>{fmt(row.best, 0)} 万</span> },
            { label: '较差 10%', render: row => <span>{fmt(row.worst, 0)} 万</span> },
          ]}
          caption="Estrada 股债配置回测"
        />
        <p className="mt-2 text-[11px] leading-relaxed text-muted">
          书中称 90/10、80/20、70/30 的失败率均低于 5%；90/10 平均剩余比 60/40 高约 108%。这是历史回测，不是未来保证。
        </p>
      </SectionCard>

      <SectionCard
        title={<span className="flex items-center gap-2"><TrendingUp className="h-4 w-4 text-accent" aria-hidden="true" />全生命周期执行流程</span>}
        subtitle="书中按年龄给出的实施建议；具体配置与账户规则以本地制度为准。"
      >
        <div className="space-y-2">
          {LONG_LIFECYCLE.map(phase => (
            <div key={phase.phase} className="rounded-card border border-border bg-base/40 p-3">
              <h3 className="text-sm font-semibold text-foreground">{phase.phase}</h3>
              <ul className="mt-2 space-y-1">
                {phase.actions.map(action => (
                  <li key={action} className="flex items-start gap-1.5 text-xs leading-relaxed text-secondary">
                    <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-muted" aria-hidden="true" />
                    <span>{action}</span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </SectionCard>

      <SectionCard
        title="核心子策略"
        subtitle="按“逻辑—规则—参数—风险—出处”组织；税制、保险、杠杆等美国专属内容单独标注。"
      >
        <div className="grid gap-3 lg:grid-cols-2">
          {LONG_RULES.map(rule => <RuleCard key={rule.id} rule={rule} />)}
        </div>
      </SectionCard>

      <SectionCard
        title="六大心理误区"
        subtitle="书中第 25 章；与策略组三的行为原则互相印证。"
      >
        <DataTable
          rows={LONG_PITFALLS}
          rowKey={row => row.name}
          columns={[
            { label: '误区', render: row => <span className="font-medium text-foreground">{row.name}</span> },
            { label: '表现', render: row => <span>{row.behavior}</span> },
            { label: '对策', render: row => <span className="text-accent">{row.action}</span> },
          ]}
          caption="长期投资六大心理误区"
        />
      </SectionCard>

      <SectionCard
        title="家庭投资检查清单"
        subtitle="勾选状态只保存在本机浏览器。"
      >
        <div className="grid gap-3 lg:grid-cols-2">
          {LONG_CHECKLISTS.map(section => <ChecklistSection key={section.id} section={section} />)}
        </div>
      </SectionCard>

      <details className="rounded-card border border-border bg-surface p-4">
        <summary className="cursor-pointer text-sm font-semibold text-foreground">按年龄的百万美元定投表（书中 C1，美元）</summary>
        <p className="mt-2 text-[11px] leading-relaxed text-muted">
          目标 100 万美元、年化 10%、到 65 岁；越早开始，年投入越少。美国市场与美元口径，仅作时间价值的参考。
        </p>
        <div className="mt-2">
          <DataTable
            rows={LONG_DCA_AGE}
            rowKey={row => row.age}
            columns={[
              { label: '开始年龄', render: row => <span className="font-mono">{row.age} 岁</span> },
              { label: '每年投入', render: row => <span>{fmt(row.annualUsd, 0)} 美元</span> },
              { label: '每月投入', render: row => <span>{fmt(row.monthlyUsd, 0)} 美元</span> },
            ]}
            caption="按年龄的定投金额表"
          />
        </div>
      </details>

      <Callout tone="warn" title="局限性与适用边界">
        <ul className="list-disc space-y-1 pl-4">
          {LONG_LIMITATIONS.map(item => <li key={item}>{item}</li>)}
        </ul>
      </Callout>
    </div>
  )
}
