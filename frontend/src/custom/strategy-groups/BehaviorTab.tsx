import { useEffect } from 'react'
import { ClipboardCheck, Heart, Shield, Target } from 'lucide-react'
import { Callout, ChecklistSection, DataTable, Field, RuleCard, SectionCard, Tag } from './components'
import {
  ANNUAL_REVIEW_QUESTIONS,
  BEHAVIOR_CHECKS,
  BEHAVIOR_MATRIX_LIFE,
  BEHAVIOR_MATRIX_MARKET,
  BEHAVIOR_PRINCIPLES,
  BEHAVIOR_RISK_RULES,
  MONEY_AUTOBIOGRAPHY,
  NON_NEGOTIABLES,
  type ChecklistSectionData,
} from './data'
import { usePersistedState } from './usePersistedState'
import { cn } from '@/lib/cn'

const NON_NEGOTIABLE_SECTION: ChecklistSectionData = {
  id: 'non-negotiables',
  title: '非卖品清单',
  hint: '任何决策若可能损害清单中的任一项，默认否决。',
  items: NON_NEGOTIABLES.map((text, index) => ({ id: `non-negotiable-${index}`, text })),
}

const BEHAVIOR_LIMITATIONS = [
  '美国语境：401(k)、Roth、529、标普 500、社保与按揭抵税都是美国制度；中国读者需把原则翻译成本地工具与税制。',
  '不是操作手册：全书没有给出适用于读者的具体股债比例、行业配置、买卖时点或基金代码。',
  '案例以轶事与历史统计为主，存在幸存者偏差；作者自身的现金比例、无房贷等是个人选择，不是普遍最优。',
  '行为建议有边界：成瘾性消费、严重心理疾病、贫困陷阱等结构性问题，需要专业帮助与社会支持。',
  '写于 2020 年，数据截至 2019–2020 年；原则应稳定，案例与数字需随时代更新。',
  '不能消除风险：所有策略都只是提高存活与坚持的概率，不保证收益。',
]

/** 问题文本 → 稳定持久化键: 调整题目顺序不会把旧答案映射到新问题。 */
function stableQuestionKey(text: string): string {
  let hash = 0
  for (let i = 0; i < text.length; i += 1) hash = (Math.imul(31, hash) + text.charCodeAt(i)) | 0
  return `q-${(hash >>> 0).toString(36)}`
}

function QuestionNotes({
  questions,
  storageKey,
}: {
  questions: string[]
  storageKey: string
}) {
  const [notes, setNotes] = usePersistedState<Record<string, string>>(storageKey, {})
  // 挂载时把旧版本按数组下标存的答案一次性迁到文本键; 题目顺序变化时
  // 不再把旧答案映射到新问题 (迁移只在键不存在时发生)。
  useEffect(() => {
    setNotes(prev => {
      let next: Record<string, string> | null = null
      questions.forEach((question, index) => {
        const key = stableQuestionKey(question)
        const legacy = prev[index]
        if (!(key in prev) && typeof legacy === 'string') {
          if (!next) next = { ...prev }
          next[key] = legacy
          delete next[index]
        }
      })
      return next ?? prev
    })
  }, [questions, setNotes])
  return (
    <div className="space-y-3">
      {questions.map((question, index) => {
        const key = stableQuestionKey(question)
        return (
          <label key={question} className="block text-xs text-secondary">
            <span className="font-medium text-foreground">{index + 1}. {question}</span>
            <textarea
              rows={2}
              value={notes[key] ?? ''}
              onChange={event => setNotes(prev => ({ ...prev, [key]: event.target.value }))}
              placeholder="写下你的答案（仅保存在本机浏览器）"
              className="mt-1.5 w-full resize-y rounded-btn border border-border bg-base px-2.5 py-2 text-xs leading-relaxed text-foreground outline-none transition-colors placeholder:text-muted/70 focus:border-accent"
            />
          </label>
        )
      })}
    </div>
  )
}

const DRAWDOWN_OPTIONS = [
  { id: 'yes', label: '会卖' },
  { id: 'unsure', label: '不确定' },
  { id: 'no', label: '不会卖' },
] as const

type DrawdownAnswer = typeof DRAWDOWN_OPTIONS[number]['id'] | ''

export function BehaviorTab() {
  const [enough, setEnough] = usePersistedState<{ assets: string; income: string; untouchable: string }>(
    'behavior-enough',
    { assets: '', income: '', untouchable: '' },
  )
  const [drawdown, setDrawdown] = usePersistedState<DrawdownAnswer>('behavior-drawdown', '')

  const drawdownMessage = drawdown === 'yes'
    ? '先降低风险资产，直到答案变成“不会卖”。否则你不是在执行长期策略，而是在用短期情绪管理长期资金。'
    : drawdown === 'unsure'
      ? '把仓位降到睡得着的水平。容错空间比精确更重要；如果答案仍不确定，就再降低风险资产。'
      : drawdown === 'no'
        ? '把这条答案写进投资政策声明，并在下一次回撤时重读。长期乐观需要短期偏执保护。'
        : '用“30% 下跌时我还会不会卖”测试仓位；如果会卖，就降低风险资产。'

  return (
    <div className="space-y-4">
      <Callout tone="info" title="书中原则与实施建议">
        书中原则是作者观点；“可执行规则”、计算器与清单是编者依据原则转化的实施建议，不是作者原话。
      </Callout>
      <div className="grid gap-4 xl:grid-cols-2">
        <SectionCard
          title={<span className="flex items-center gap-2"><Target className="h-4 w-4 text-accent" aria-hidden="true" />定义“足够”</span>}
          subtitle="写三行数字：足够组合、足够收入、不可动用的资本。书中没有给出统一数字，这里只帮你把判断写下来。"
        >
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="足够资产" value={enough.assets} onChange={value => setEnough(prev => ({ ...prev, assets: value }))} unit="万" min="0" />
            <Field label="足够收入" value={enough.income} onChange={value => setEnough(prev => ({ ...prev, income: value }))} unit="万/年" min="0" />
            <Field label="不可动用资本" value={enough.untouchable} onChange={value => setEnough(prev => ({ ...prev, untouchable: value }))} unit="万" min="0" />
          </div>
          <div className="mt-3 rounded-btn border border-accent/25 bg-accent/5 px-3 py-2 text-[11px] leading-relaxed text-secondary">
            <span className="font-medium text-accent">你的足够线：</span>
            资产 {enough.assets || '—'} 万 / 收入 {enough.income || '—'} 万/年 / 不可动用 {enough.untouchable || '—'} 万。
            收入上涨时先增加储蓄，再考虑升级生活；不把可见的最富者当作参照组。
          </div>
          <div className="mt-3">
            <ChecklistSection section={NON_NEGOTIABLE_SECTION} />
          </div>
        </SectionCard>

        <SectionCard
          title={<span className="flex items-center gap-2"><Shield className="h-4 w-4 text-accent" aria-hidden="true" />30% 下跌测试</span>}
          subtitle="仓位不是由收益目标决定，而是由你在坏消息里能不能坚持决定。"
        >
          <div role="group" aria-label="30% 下跌时我会卖出吗" className="flex flex-wrap gap-1.5">
            {DRAWDOWN_OPTIONS.map(option => (
              <button
                key={option.id}
                type="button"
                aria-pressed={drawdown === option.id}
                onClick={() => setDrawdown(option.id)}
                className={cn(
                  'rounded-btn border px-3 py-1.5 text-xs transition-colors',
                  drawdown === option.id
                    ? 'border-accent/40 bg-accent/15 text-accent'
                    : 'border-border bg-base/40 text-secondary hover:bg-elevated hover:text-foreground',
                )}
              >
                {option.label}
              </button>
            ))}
            {drawdown && (
              <button type="button" onClick={() => setDrawdown('')} className="rounded-btn px-2 py-1.5 text-xs text-muted hover:text-foreground">
                重置
              </button>
            )}
          </div>
          <Callout tone={drawdown === 'yes' ? 'danger' : drawdown === 'no' ? 'info' : 'warn'} className="mt-3">
            {drawdownMessage}
          </Callout>
          <p className="mt-3 text-[11px] leading-relaxed text-muted">
            书中没有统一配置比例；作者在自白章说，他除房产外约 20% 持有现金，但这只是他个人的选择，不是通用建议。
          </p>
        </SectionCard>
      </div>

      <SectionCard
        title="金钱自传：诊断你的金钱故事"
        subtitle="把“我以为的客观”还原为“我的经历”；识别自己用来填补空白的完整叙事，并把历史当作校准工具而不是未来地图。"
      >
        <QuestionNotes questions={MONEY_AUTOBIOGRAPHY} storageKey="behavior-autobiography" />
      </SectionCard>

      <SectionCard
        title={<span className="flex items-center gap-2"><Shield className="h-4 w-4 text-accent" aria-hidden="true" />行为风险控制规则</span>}
        subtitle="编者依据书中原则编写的实施建议，不是作者原话。"
      >
        <div className="grid gap-3 sm:grid-cols-2">
          {BEHAVIOR_RISK_RULES.map(section => (
            <div key={section.id} className="rounded-card border border-border bg-base/40 p-3">
              <h3 className="text-xs font-semibold text-foreground">{section.title}</h3>
              <ul className="mt-2 space-y-1">
                {section.items.map(item => (
                  <li key={item} className="flex items-start gap-1.5 text-[11px] leading-relaxed text-secondary">
                    <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-accent/70" aria-hidden="true" />
                    <span>{item}</span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </SectionCard>

      <SectionCard
        title={<span className="flex items-center gap-2"><ClipboardCheck className="h-4 w-4 text-accent" aria-hidden="true" />心理与纪律清单</span>}
        subtitle="清单为编者实施建议，不是作者原话；勾选状态只保存在本机浏览器。"
        right={<Tag>实施建议</Tag>}
      >
        <div className="grid gap-3 lg:grid-cols-2">
          {BEHAVIOR_CHECKS.map(section => <ChecklistSection key={section.id} section={section} />)}
        </div>
      </SectionCard>

      <SectionCard
        title="年度复盘"
        subtitle="每年固定一天回答；复盘只改流程，不因一年好坏就推翻长期策略。"
      >
        <QuestionNotes questions={ANNUAL_REVIEW_QUESTIONS} storageKey="behavior-annual-review" />
      </SectionCard>

      <div className="grid gap-4 xl:grid-cols-2">
        <SectionCard title="人生阶段矩阵" subtitle="编者实施建议；同一市场情形，在不同人生阶段的后果不同。">
          <DataTable
            rows={BEHAVIOR_MATRIX_LIFE}
            rowKey={row => row.stage}
            columns={[
              { label: '阶段', render: row => <span className="font-medium text-foreground">{row.stage}</span> },
              { label: '主要风险', render: row => <span>{row.risk}</span> },
              { label: '对应原则', render: row => <span className="font-mono">{row.principles}</span> },
              { label: '实施建议', render: row => <span className="text-accent">{row.action}</span> },
            ]}
            caption="人生阶段行为矩阵"
          />
        </SectionCard>
        <SectionCard title="市场情形矩阵" subtitle="补充原则：任何阶段，都先保证“不会被强制卖出”。">
          <DataTable
            rows={BEHAVIOR_MATRIX_MARKET}
            rowKey={row => row.market}
            columns={[
              { label: '情形', render: row => <span className="font-medium text-foreground">{row.market}</span> },
              { label: '行为风险', render: row => <span>{row.risk}</span> },
              { label: '对应原则', render: row => <span className="font-mono">{row.principles}</span> },
              { label: '实施建议', render: row => <span className="text-accent">{row.action}</span> },
            ]}
            caption="市场情形行为矩阵"
          />
        </SectionCard>
      </div>

      <SectionCard
        title={<span className="flex items-center gap-2"><Heart className="h-4 w-4 text-accent" aria-hidden="true" />核心原则</span>}
        subtitle="原则为书中观点；每条下的可执行动作为编者实施建议，不是作者原话。"
        right={<Tag>可执行动作为实施建议</Tag>}
      >
        <div className="grid gap-3 lg:grid-cols-2">
          {BEHAVIOR_PRINCIPLES.map(rule => <RuleCard key={rule.id} rule={rule} />)}
        </div>
      </SectionCard>

      <Callout tone="warn" title="局限性与适用边界">
        <ul className="list-disc space-y-1 pl-4">
          {BEHAVIOR_LIMITATIONS.map(item => <li key={item}>{item}</li>)}
        </ul>
      </Callout>
    </div>
  )
}
