import { PageHeader } from '@/components/PageHeader'
import { Quote } from 'lucide-react'
import { Callout, SectionCard, TabBar, Tag, type TabItem } from './components'
import { GROUPS, type GroupId } from './data'
import { OverviewTab } from './OverviewTab'
import { ShortTab } from './ShortTab'
import { LongTab } from './LongTab'
import { BehaviorTab } from './BehaviorTab'
import { usePersistedState } from './usePersistedState'

const TABS: TabItem<GroupId>[] = [
  { id: 'overview', label: '总览', hint: '三套体系对比' },
  { id: 'short', label: '策略组一 · 短线', hint: '工具箱与战术' },
  { id: 'long', label: '策略组二 · 长线', hint: '指数与财务自由' },
  { id: 'behavior', label: '策略组三 · 行为', hint: '金钱心理学' },
]

export function StrategyGroupsPage() {
  const [storedActive, setStoredActive] = usePersistedState<GroupId>('active-tab', 'overview')
  // localStorage 里可能是旧版本/非法值；回退到总览，避免页面空白。
  const active = TABS.some(tab => tab.id === storedActive) ? storedActive : 'overview'
  const setActive = (id: GroupId) => setStoredActive(id)
  // 总览卡片的“打开”会卸载触发按钮；切换后把焦点交给对应 tab，避免键盘/读屏用户丢失位置。
  const openGroup = (id: Exclude<GroupId, 'overview'>) => {
    setActive(id)
    requestAnimationFrame(() => document.getElementById(`strategy-groups-tab-${id}`)?.focus())
  }
  const group = GROUPS.find(item => item.id === active)

  return (
    <div className="min-h-full bg-base">
      <PageHeader
        title="策略组"
        subtitle="三套书籍提炼体系 · 短线工具箱 / 长期指数 / 行为财富 · 计算器与清单只保存在本机"
        titleExtra={<Tag tone="accent">学习研究 · 非投资建议</Tag>}
        right={<span className="hidden text-[10px] text-muted sm:block">计算不读取行情 · 清单不上传</span>}
      />
      <div className="mx-auto max-w-[1400px] space-y-4 p-4 lg:p-5">
        <TabBar items={TABS} value={active} onChange={setActive} label="策略组视图" />

        <div
          role="tabpanel"
          id="strategy-groups-panel"
          aria-labelledby={`strategy-groups-tab-${active}`}
        >
          {active === 'overview' && (
            <OverviewTab onOpen={openGroup} />
          )}

          {group && active !== 'overview' && (
            <>
              <SectionCard className="border-accent/20 bg-gradient-to-br from-surface to-accent/5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[10px] text-muted">{group.index}</span>
                      <h2 className="text-lg font-semibold text-foreground">{group.title}</h2>
                      <Tag tone="accent">{group.horizon.split('；')[0]}</Tag>
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-secondary">{group.positioning}</p>
                    <p className="mt-1 text-[11px] leading-relaxed text-muted">{group.source}</p>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {group.tags.map(tag => <Tag key={tag}>{tag}</Tag>)}
                  </div>
                </div>
                <div className="mt-3 grid gap-2 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
                  <Callout tone="quote" className="bg-surface/70">
                    <Quote className="mr-1 inline h-3 w-3 text-accent" aria-hidden="true" />
                    {group.quote.text}
                    <span className="ml-1 text-muted">——{group.quote.source}</span>
                  </Callout>
                  <div className="rounded-card border border-border/70 bg-surface/70 p-3 text-xs leading-relaxed text-secondary">
                    <span className="font-medium text-foreground">核心逻辑：</span>{group.coreLogic}
                  </div>
                </div>
              </SectionCard>

              {active === 'short' && <ShortTab />}
              {active === 'long' && <LongTab />}
              {active === 'behavior' && <BehaviorTab />}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
