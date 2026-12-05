import { ArrowRight, Brain, Scale, Timer, TrendingUp } from 'lucide-react'
import { Callout, DataTable, SectionCard, Tag } from './components'
import {
  DISCLAIMER,
  GROUPS,
  OVERVIEW_COMPARISON,
  OVERVIEW_LAYERS,
  type GroupId,
} from './data'
import { cn } from '@/lib/cn'

const GROUP_ICONS = {
  short: Timer,
  long: TrendingUp,
  behavior: Brain,
} as const

export function OverviewTab({ onOpen }: { onOpen: (id: Exclude<GroupId, 'overview'>) => void }) {
  return (
    <div className="space-y-4">
      <div className="grid gap-3 lg:grid-cols-3">
        {GROUPS.map(group => {
          const Icon = GROUP_ICONS[group.id]
          return (
            <article key={group.id} className="flex flex-col rounded-card border border-border bg-surface p-4">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-sm font-semibold text-foreground">
                  <Icon className="h-4 w-4 text-accent" aria-hidden="true" />
                  {group.index} · {group.title}
                </span>
                <Tag tone="accent">{group.horizon.split('；')[0]}</Tag>
              </div>
              <p className="mt-2 text-xs leading-relaxed text-secondary">{group.coreLogic}</p>
              <div className="mt-3 flex flex-wrap gap-1.5">
                {group.tags.map(tag => <Tag key={tag}>{tag}</Tag>)}
              </div>
              <div className="mt-auto flex items-end justify-between gap-2 pt-4">
                <p className="text-[10px] leading-relaxed text-muted">{group.source}</p>
                <button
                  type="button"
                  onClick={() => onOpen(group.id)}
                  aria-label={`打开 ${group.index} · ${group.title}`}
                  className="inline-flex shrink-0 items-center gap-1 rounded-btn border border-accent/30 bg-accent/10 px-2.5 py-1.5 text-[11px] font-medium text-accent hover:bg-accent/15"
                >
                  打开<ArrowRight className="h-3 w-3" aria-hidden="true" />
                </button>
              </div>
            </article>
          )
        })}
      </div>

      <SectionCard
        title="同一个问题，三套体系怎么回答"
        subtitle="不是谁对谁错，而是服务于完全不同的资金与人生阶段。混合使用是最危险的用法。"
      >
        <DataTable
          rows={OVERVIEW_COMPARISON}
          rowKey={row => row.question}
          columns={[
            { label: '问题', render: row => <span className="font-medium text-foreground">{row.question}</span> },
            { label: '策略组一 · 短线', render: row => <span>{row.short}</span> },
            { label: '策略组二 · 长线', render: row => <span>{row.long}</span> },
            { label: '策略组三 · 行为', render: row => <span>{row.behavior}</span> },
          ]}
          caption="三套策略组关键问题对比"
        />
      </SectionCard>

      <SectionCard
        title="如果要同时使用：资金分层，而不是策略混合"
        subtitle="编者建议，不属于任何一本书的原文。"
      >
        <div className="grid gap-3 sm:grid-cols-2">
          {OVERVIEW_LAYERS.map((layer, index) => (
            <div key={layer.title} className={cn(
              'rounded-card border p-3',
              index === 2 ? 'border-warning/30 bg-warning/5' : 'border-border bg-base/40',
            )}>
              <div className="flex items-center gap-2">
                <span className="font-mono text-[10px] text-muted">0{index + 1}</span>
                <h3 className="text-xs font-semibold text-foreground">{layer.title}</h3>
              </div>
              <p className="mt-1.5 text-xs leading-relaxed text-secondary">{layer.text}</p>
            </div>
          ))}
        </div>
        <div className="mt-3 flex items-center gap-2 rounded-btn border border-border/70 bg-elevated/40 px-3 py-2 text-[11px] text-secondary">
          <Scale className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
          核心资金与卫星资金分账管理；核心仓位的“不止损”不能用于短线仓位，短线仓位的“频繁进出”不能用于退休账户。
        </div>
      </SectionCard>

      <Callout tone="warn" title="使用前先读局限">
        {DISCLAIMER}
      </Callout>
    </div>
  )
}
