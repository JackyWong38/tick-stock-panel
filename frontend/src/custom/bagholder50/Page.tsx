import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowDownRight, ArrowUpRight, ExternalLink, RefreshCw } from 'lucide-react'
import { PageHeader } from '@/components/PageHeader'
import { openStockPreview } from '@/extensions/stockPreview'
import { api, type Bagholder50ViewKey } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { Bagholder50HistoryChart } from './HistoryChart'
import { Bagholder50LocalReplica } from './LocalReplica'

const OFFICIAL_URL = 'https://indices-toocoldcc.pages.dev/'
const METHODOLOGY_URL = 'https://github.com/toocoldcc/bagholder50/blob/main/docs/methodology.md'
type HistoryRange = '1y' | 'all'

const VIEW_META: Record<Bagholder50ViewKey, { label: string; empty: string }> = {
  holdings_today: { label: '今日持有', empty: '当前没有今日持有标的' },
  avoid_tomorrow: { label: '下个交易日避雷', empty: '当前没有下个交易日避雷标的' },
}

function formatPct(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? '—' : `${(value * 100).toFixed(2)}%`
}

function formatPoint(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? '—' : Number(value).toFixed(4)
}

function formatUpdateTime(value: string | null | undefined) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return `${value.replace('T', ' ').slice(0, 16)} 北京时间`
  const formatted = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(date)
  return `${formatted} 北京时间`
}

function localDateDaysAgo(days: number) {
  const date = new Date()
  date.setDate(date.getDate() - days)
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

function Metric({ label, value, hint, positive }: { label: string; value: string; hint?: string; positive?: boolean | null }) {
  const color = positive == null ? 'text-foreground' : positive ? 'text-bull' : 'text-bear'
  return (
    <div className="min-w-0 rounded-xl border border-border/70 bg-base/70 px-3 py-3 sm:px-4">
      <div className="text-[10px] text-muted">{label}</div>
      <div className={`mt-1 truncate font-mono text-lg font-semibold tabular-nums ${color}`}>{value}</div>
      {hint && <div className="mt-1 truncate text-[10px] text-muted">{hint}</div>}
    </div>
  )
}

export function Bagholder50Page() {
  const [activePane, setActivePane] = useState<'published' | 'local'>('published')
  const [manualView, setManualView] = useState<Bagholder50ViewKey | null>(null)
  const [historyRange, setHistoryRange] = useState<HistoryRange>('1y')
  const summary = useQuery({
    queryKey: QK.bagholder50,
    queryFn: api.bagholder50Summary,
    staleTime: 60_000,
    refetchInterval: 60_000,
    retry: 1,
    enabled: activePane === 'published',
  })
  const history = useQuery({
    queryKey: QK.bagholder50History,
    queryFn: api.bagholder50History,
    staleTime: 5 * 60_000,
    refetchInterval: 5 * 60_000,
    retry: 1,
    enabled: activePane === 'published',
  })

  const selectedView = manualView ?? summary.data?.selected_view ?? 'avoid_tomorrow'
  const view = summary.data?.views[selectedView]
  const allPoints = history.data?.points ?? []
  const displayedPoints = useMemo(() => {
    if (historyRange === 'all' || allPoints.length === 0) return allPoints
    const from = localDateDaysAgo(365)
    const inRange = allPoints.filter(point => point.date >= from)
    return inRange.length ? inRange : allPoints
  }, [allPoints, historyRange])

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        title="韭菜50"
        subtitle="散户拥挤度观察 · 官方理论指数与交易日名单"
        className="pl-14 md:pl-5"
        right={
          <div className="flex shrink-0 items-center gap-3 pr-5 text-[10px]">
            <a href={OFFICIAL_URL} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-secondary transition hover:text-accent">
              官方主页 <ExternalLink className="h-3 w-3" />
            </a>
            <a href={METHODOLOGY_URL} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-secondary transition hover:text-accent">
              方法说明 <ExternalLink className="h-3 w-3" />
            </a>
          </div>
        }
      />

      <main className="min-h-0 flex-1 overflow-y-auto px-4 pb-6 pt-4 sm:px-5">
        <div className="mb-4 inline-flex rounded-lg border border-border bg-base/80 p-0.5" role="tablist" aria-label="韭菜50功能">
          <button type="button" role="tab" aria-selected={activePane === 'published'} onClick={() => setActivePane('published')}
            className={`rounded-md px-3 py-1.5 text-[10px] transition sm:text-xs ${activePane === 'published' ? 'bg-accent/15 font-medium text-accent' : 'text-secondary hover:text-foreground'}`}>
            官方指数
          </button>
          <button type="button" role="tab" aria-selected={activePane === 'local'} onClick={() => setActivePane('local')}
            className={`rounded-md px-3 py-1.5 text-[10px] transition sm:text-xs ${activePane === 'local' ? 'bg-accent/15 font-medium text-accent' : 'text-secondary hover:text-foreground'}`}>
            本地复现
          </button>
        </div>
        {activePane === 'local' ? <Bagholder50LocalReplica /> : (
        <>
        {summary.isPending ? (
          <div role="status" className="mb-4 rounded-xl border border-border bg-surface/70 px-4 py-5 text-xs text-muted">正在读取韭菜50官方数据…</div>
        ) : summary.isError ? (
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger/5 px-4 py-3 text-xs text-secondary" role="alert">
            <span>暂时无法读取韭菜50数据，请稍后重试。</span>
            <button type="button" onClick={() => void summary.refetch()} className="inline-flex items-center gap-1 rounded-md border border-border px-2.5 py-1.5 text-foreground hover:border-accent/40">
              <RefreshCw className="h-3 w-3" /> 重试
            </button>
          </div>
        ) : summary.data ? (
          <>
            <section aria-label="韭菜50摘要" className="mb-4 rounded-2xl border border-rose-400/20 bg-gradient-to-br from-rose-500/[0.08] via-surface/80 to-base px-4 py-4 sm:px-5">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-[11px] text-secondary">
                  <span className="h-1.5 w-1.5 rounded-full bg-rose-400" />
                  官方理论指数
                  <span className="text-muted">·</span>
                  数据日 {summary.data.latest_date}
                </div>
                <span className="rounded-full border border-rose-300/20 bg-rose-300/10 px-2.5 py-1 text-[10px] text-rose-300">理论数据，不代表实盘收益</span>
              </div>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5">
                <Metric label="指数点位" value={formatPoint(summary.data.latest_point)} hint="2016-01-04 起 · 基点 1000" />
                <Metric label="年化收益" value={formatPct(summary.data.annualized_return)} positive={summary.data.annualized_return == null ? null : summary.data.annualized_return >= 0} />
                <Metric label="近 1 日" value={formatPct(summary.data.recent_returns['1d'])} positive={summary.data.recent_returns['1d'] == null ? null : summary.data.recent_returns['1d'] >= 0} />
                <Metric label="近 5 日" value={formatPct(summary.data.recent_returns['5d'])} positive={summary.data.recent_returns['5d'] == null ? null : summary.data.recent_returns['5d'] >= 0} />
                <Metric label="近 20 日" value={formatPct(summary.data.recent_returns['20d'])} positive={summary.data.recent_returns['20d'] == null ? null : summary.data.recent_returns['20d'] >= 0} />
              </div>
              <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-[10px] text-muted">
                <span>最近发布：{formatUpdateTime(summary.data.published_at)}</span>
                <span>预计更新：{formatUpdateTime(summary.data.expected_update_time)}</span>
                <span>涨跌按来源小数值 × 100 展示 · 评分按 0–100 展示</span>
              </div>
            </section>

            <section className="mb-4 rounded-2xl border border-border bg-surface/60 p-4 sm:p-5" aria-labelledby="bagholder-history-title">
              <div className="mb-2 flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h2 id="bagholder-history-title" className="text-sm font-semibold text-foreground">理论指数走势</h2>
                  <p className="mt-1 text-[10px] text-muted">
                    {displayedPoints.length ? `${displayedPoints[0].date} — ${displayedPoints[displayedPoints.length - 1].date}` : '官方历史数据'}
                    {history.data?.publication_start ? ` · 公开发布后表现自 ${history.data.publication_start} 起` : ''}
                  </p>
                </div>
                <div className="inline-flex rounded-lg border border-border bg-base/80 p-0.5" aria-label="历史曲线时间范围">
                  {(['1y', 'all'] as const).map(range => (
                    <button key={range} type="button" aria-pressed={historyRange === range} onClick={() => setHistoryRange(range)}
                      className={`rounded-md px-3 py-1 text-[10px] transition ${historyRange === range ? 'bg-accent/15 text-accent' : 'text-secondary hover:text-foreground'}`}>
                      {range === '1y' ? '近一年' : '全部'}
                    </button>
                  ))}
                </div>
              </div>
              {history.isPending ? (
                <div className="grid h-[250px] place-items-center text-xs text-muted sm:h-[300px]" role="status">正在读取历史曲线…</div>
              ) : history.isError ? (
                <div className="grid h-[250px] place-items-center text-xs text-secondary sm:h-[300px]" role="alert">历史曲线暂时不可用。摘要和名单仍可查看。</div>
              ) : displayedPoints.length ? (
                <Bagholder50HistoryChart points={displayedPoints} />
              ) : (
                <div className="grid h-[250px] place-items-center text-xs text-muted">暂无官方历史点位</div>
              )}
              <p className="mt-1 text-[10px] text-muted">曲线按官方收盘点位绘制；理论历史表现不含实际交易成本与成交差异。</p>
            </section>

            <section className="overflow-hidden rounded-2xl border border-border bg-surface/60" aria-labelledby="bagholder-list-title">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3 sm:px-5">
                <div className="min-w-0">
                  <h2 id="bagholder-list-title" className="text-sm font-semibold text-foreground">交易日名单</h2>
                  <p className="mt-1 text-[10px] text-muted">
                    {view?.signal_date ? `信号日 ${view.signal_date}` : '等待信号日'}
                    <span className="mx-1.5">·</span>
                    {view?.trade_date ? `对应交易日 ${view.trade_date}` : '交易日待定'}
                    <span className="mx-1.5">·</span>
                    默认视图：{VIEW_META[summary.data.selected_view].label}
                  </p>
                </div>
                <div className="inline-flex max-w-full flex-wrap rounded-lg border border-border bg-base/80 p-0.5" role="tablist" aria-label="韭菜50名单类型">
                  {(Object.keys(VIEW_META) as Bagholder50ViewKey[]).map(key => {
                    const active = selectedView === key
                    const pending = summary.data?.views[key].status === 'not_ready'
                    return (
                      <button key={key} type="button" role="tab" aria-selected={active} onClick={() => setManualView(key)}
                        className={`rounded-md px-3 py-1.5 text-[10px] transition sm:text-xs ${active ? 'bg-accent/15 font-medium text-accent' : 'text-secondary hover:text-foreground'}`}>
                        {VIEW_META[key].label}{pending ? <span className="ml-1 text-muted">· 待发布</span> : null}
                      </button>
                    )
                  })}
                </div>
              </div>

              {!view || view.status === 'not_ready' ? (
                <div className="px-4 py-9 text-center sm:px-5" role="status">
                  <div className="mx-auto mb-2 grid h-9 w-9 place-items-center rounded-full bg-elevated text-muted">
                    <RefreshCw className="h-4 w-4" />
                  </div>
                  <div className="text-xs font-medium text-foreground">{VIEW_META[selectedView].label}名单待发布</div>
                  <p className="mx-auto mt-1 max-w-lg text-[10px] leading-5 text-muted">
                    官方数据尚未提供这组名单。预计更新时间：{formatUpdateTime(summary.data.expected_update_time)}。名单发布后会自动更新。
                  </p>
                </div>
              ) : view.items.length === 0 ? (
                <div className="px-4 py-10 text-center text-xs text-muted" role="status">{VIEW_META[selectedView].empty}</div>
              ) : (
                <>
                  <div className="border-b border-border/70 bg-base/40 px-4 py-2 text-[10px] text-muted sm:hidden">名单发布涨跌幅 · 拥挤度评分</div>
                  <div className="hidden grid-cols-[minmax(0,1.7fr)_minmax(110px,0.75fr)_minmax(110px,0.8fr)_72px] gap-3 border-b border-border/70 bg-base/40 px-5 py-2 text-[10px] text-muted sm:grid">
                    <span>证券</span><span>名单发布涨跌幅</span><span>拥挤度评分</span><span className="text-right">排名</span>
                  </div>
                  <div className="divide-y divide-border/60">
                    {view.items.map(item => {
                      const returnUp = item.today_return >= 0
                      const ReturnIcon = returnUp ? ArrowUpRight : ArrowDownRight
                      return (
                        <button key={item.ts_code} type="button" onClick={() => openStockPreview({ symbol: item.ts_code, name: item.name })}
                          className="w-full px-4 py-2.5 text-left transition hover:bg-elevated/60 sm:px-5 sm:py-3">
                          <span className="flex items-center justify-between gap-3 sm:hidden">
                            <span className="min-w-0 truncate text-xs font-medium text-foreground">{item.name}<span className="ml-2 font-mono text-[10px] font-normal text-muted">{item.ts_code}</span></span>
                            <span className="shrink-0 font-mono text-[10px] text-muted">#{item.bagholder_rank}</span>
                          </span>
                          <span className="mt-1 flex items-center justify-between gap-3 sm:hidden">
                            <span className="text-[10px] text-muted">评分 <b className="ml-1 font-mono font-medium text-foreground">{(item.bagholder_score * 100).toFixed(1)}</b></span>
                            <span className={`inline-flex shrink-0 items-center gap-0.5 font-mono text-xs tabular-nums ${returnUp ? 'text-bull' : 'text-bear'}`}>
                              <ReturnIcon className="h-3 w-3" />{formatPct(item.today_return)}
                            </span>
                          </span>
                          <span className="hidden grid-cols-[minmax(0,1.7fr)_minmax(110px,0.75fr)_minmax(110px,0.8fr)_72px] items-center gap-3 sm:grid">
                            <span className="min-w-0">
                              <span className="block truncate text-xs font-medium text-foreground">{item.name}</span>
                              <span className="mt-0.5 block font-mono text-[10px] text-muted">{item.ts_code}</span>
                            </span>
                            <span className={`font-mono text-xs tabular-nums ${returnUp ? 'text-bull' : 'text-bear'}`}>{formatPct(item.today_return)}</span>
                            <span className="text-[10px] text-muted">{(item.bagholder_score * 100).toFixed(1)}</span>
                            <span className="text-right font-mono text-[10px] text-muted">#{item.bagholder_rank}</span>
                          </span>
                        </button>
                      )
                    })}
                  </div>
                  <div className="border-t border-border/60 px-4 py-2 text-[10px] text-muted sm:px-5">
                    名单发布涨跌幅按来源数值 × 100 展示；点击证券可打开 TSP 个股详情。
                  </div>
                </>
              )}
            </section>
          </>
        ) : null}
        </>
        )}
      </main>
    </div>
  )
}
