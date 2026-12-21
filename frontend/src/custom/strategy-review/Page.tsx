import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity, AlertTriangle, ArrowDown, ArrowUp, CalendarDays, Check, ChevronDown,
  ChevronsUpDown, Layers3, RefreshCw, Search,
} from 'lucide-react'
import { api, type StrategyReviewObservation, type StrategyReviewPick, type StrategyReviewPickSort, type StrategyReviewPickStatus, type StrategyReviewStrategy } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'
import { fmtPct, priceColorClass } from '@/lib/format'
import { PageHeader } from '@/components/PageHeader'
import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { openStockPreview } from '@/extensions/stockPreview'

const PAGE_SIZE = 50
type SortDirection = 'asc' | 'desc'
type Sort<K> = { key: K; direction: SortDirection }
const DEFAULT_PICK_SORT: Sort<StrategyReviewPickSort> = { key: 'signal_date', direction: 'desc' }
const PICK_COLUMNS: { key: StrategyReviewPickSort; label: string; numeric?: boolean; first?: SortDirection }[] = [
  { key: 'signal_date', label: '信号日' },
  { key: 'strategy_name', label: '策略', first: 'asc' },
  { key: 'stock', label: '标的代码', first: 'asc' },
  { key: 'status', label: '状态', first: 'asc' },
  { key: 'entry_date', label: '入场日' },
  { key: 'return_pct', label: '收益 / 价格', numeric: true },
  { key: 'stop_price', label: '止损价', numeric: true },
  { key: 'target_price', label: '目标价', numeric: true },
  { key: 'hold_days', label: '持有', numeric: true },
]

const STATUS_LABEL: Record<StrategyReviewPickStatus, string> = {
  pending: '待入场',
  observing: '跟踪中',
  closed: '已结束',
  unfilled: '未成交',
}

const EXIT_REASON_LABEL: Record<string, string> = {
  signal: '策略出场信号',
  signal_exit: '策略出场信号',
  scheduled_exit: '按计划出场',
  max_hold: '达到持有期限',
  stop_loss: '止损',
  take_profit: '止盈',
  trailing_stop: '移动止损',
  trailing_take_profit: '回撤止盈',
  entry_unavailable: '无法入场',
}

const FILTER_STATUSES: Array<{ value: '' | StrategyReviewPickStatus; label: string }> = [
  { value: '', label: '全部状态' },
  { value: 'pending', label: '待入场' },
  { value: 'observing', label: '跟踪中' },
  { value: 'closed', label: '已结束' },
  { value: 'unfilled', label: '未成交' },
]

function fmtPrice(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return '—'
  return value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function SummaryMetric({ label, value, caption, valueClass }: {
  label: string
  value: string
  caption: string
  valueClass?: string
}) {
  return (
    <div className="px-3 py-2.5">
      <dt className="text-[11px] text-muted">{label}</dt>
      <dd className={cn('mt-0.5 font-mono text-sm font-semibold tabular-nums', valueClass ?? 'text-foreground')}>{value}</dd>
      <dd className="text-[10px] text-muted">{caption}</dd>
    </div>
  )
}

function availabilityLabel(strategy: StrategyReviewStrategy) {
  if (strategy.review_mode === 'observation') return '观察型'
  if (strategy.availability === 'unsupported') return '暂无信号口径'
  if (strategy.availability === 'archived') return '已归档'
  return strategy.timeframe === '1m' ? '分钟策略' : '日线策略'
}

function AvailabilityBadge({ strategy }: { strategy: StrategyReviewStrategy }) {
  const tone = strategy.review_mode === 'observation' ? 'text-accent'
    : strategy.availability === 'unsupported' ? 'text-warning'
    : strategy.availability === 'archived' ? 'text-muted' : 'text-secondary'
  return <span className={tone}>{availabilityLabel(strategy)}</span>
}

const settledCount = (strategy: StrategyReviewStrategy) => strategy.wins + strategy.losses + strategy.flat
const STRATEGY_SORT = {
  name: (row: StrategyReviewStrategy) => row.name || row.strategy_id,
  availability: availabilityLabel,
  win_rate: (row: StrategyReviewStrategy) => row.win_rate,
  settled: settledCount,
  avg_return: (row: StrategyReviewStrategy) => row.avg_return,
  tracking: (row: StrategyReviewStrategy) => row.pending + row.observing,
  last_run_date: (row: StrategyReviewStrategy) => row.last_run_date,
}
type StrategySortKey = keyof typeof STRATEGY_SORT
const STRATEGY_COLUMNS: { key: StrategySortKey; label: string; numeric?: boolean; first?: SortDirection }[] = [
  { key: 'name', label: '策略', first: 'asc' },
  { key: 'availability', label: '周期 / 状态', first: 'asc' },
  { key: 'win_rate', label: '胜率', numeric: true },
  { key: 'settled', label: '有效结算', numeric: true },
  { key: 'avg_return', label: '平均收益', numeric: true },
  { key: 'tracking', label: '跟踪中', numeric: true },
  { key: 'last_run_date', label: '最近计算' },
]
const NAME_ORDER = new Intl.Collator('zh-CN', { numeric: true })

function nextSort<K>(current: Sort<K>, key: K, first: SortDirection): Sort<K> {
  return { key, direction: current.key === key ? current.direction === 'asc' ? 'desc' : 'asc' : first }
}

function SortHeader<K extends string>({ column, sort, onSort }: {
  column: { key: K; label: string; numeric?: boolean; first?: SortDirection }
  sort: Sort<K>
  onSort: (key: K, first: SortDirection) => void
}) {
  const active = column.key === sort.key
  const Icon = !active ? ChevronsUpDown : sort.direction === 'asc' ? ArrowUp : ArrowDown
  return <th scope="col" aria-sort={active ? sort.direction === 'asc' ? 'ascending' : 'descending' : 'none'}
    className={cn('whitespace-nowrap px-3 py-2.5 font-medium', column.numeric && 'text-right')}>
    <button type="button" onClick={() => onSort(column.key, column.first ?? 'desc')}
      className={cn('inline-flex items-center gap-1 rounded-btn hover:text-foreground focus-visible:outline focus-visible:outline-accent', active && 'text-foreground')}>
      {column.label}<Icon aria-hidden className={cn('h-3 w-3', active ? 'text-accent' : 'text-muted/60')} />
    </button>
  </th>
}

function StrategyPerformanceRow({ strategy, selected, onSelect }: {
  strategy: StrategyReviewStrategy
  selected: boolean
  onSelect: () => void
}) {
  return (
    <tr className={cn('border-b border-border/60 last:border-0 hover:bg-elevated/30', selected && 'bg-accent/10')}>
      <th scope="row" className="max-w-[240px] px-3 py-2.5 text-left font-normal">
        <button type="button" aria-pressed={selected} onClick={onSelect}
          className={cn('block max-w-full truncate text-left font-medium hover:text-accent', selected ? 'text-accent' : 'text-foreground')}
          title={strategy.name || strategy.strategy_id}>
          {strategy.name || strategy.strategy_id}
        </button>
        <span className="block truncate font-mono text-[9px] text-muted" title={strategy.strategy_id}>{strategy.strategy_id}</span>
      </th>
      <td className="whitespace-nowrap px-3 py-2.5"><AvailabilityBadge strategy={strategy} /></td>
      <td className={cn('px-3 py-2.5 text-right font-mono tabular-nums', priceColorClass(strategy.win_rate))}>{fmtPct(strategy.win_rate)}</td>
      <td className="whitespace-nowrap px-3 py-2.5 text-right tabular-nums">{settledCount(strategy)} 条 · {strategy.wins} 胜</td>
      <td className={cn('px-3 py-2.5 text-right font-mono tabular-nums', priceColorClass(strategy.avg_return))}>{fmtPct(strategy.avg_return)}</td>
      <td className="whitespace-nowrap px-3 py-2.5 text-right tabular-nums">
        {strategy.pending + strategy.observing}
        <div className="text-[9px] text-muted">待入场 {strategy.pending} · 持有 {strategy.observing}</div>
      </td>
      <td className="whitespace-nowrap px-3 py-2.5 font-mono tabular-nums">{strategy.last_run_date ?? '—'}</td>
      <td className="min-w-[130px] max-w-[260px] space-y-0.5 px-3 py-2.5 text-[10px] text-warning">
        {(strategy.message || strategy.last_run_status === 'error') && <div>{strategy.message || '最近一次策略计算未成功'}</div>}
        {strategy.target_run_status === 'ok' && <div className="text-secondary">最近交易日命中 {strategy.target_pick_count ?? 0} 条</div>}
        {strategy.target_run_status === null && <div>等待最近交易日计算</div>}
        {strategy.target_run_status === undefined && strategy.last_run_status === 'ok' && strategy.total === 0 && <div>已完成计算，当日没有命中</div>}
        {strategy.review_mode === 'observation' && <div>观察型规则：跟踪参考表现，不按实际开盘成交统计胜率</div>}
        {(strategy.observation_count ?? 0) > 0 && <div>{strategy.observation_count} 条观察样本，单独统计参考收益</div>}
        {(strategy.observation_settled ?? 0) > 0 && <div className="text-secondary">观察到期 {strategy.observation_settled} 条 · 上涨率 {fmtPct(strategy.observation_up_rate ?? null)} · 平均参考收益 {fmtPct(strategy.observation_avg_return ?? null)}</div>}
        {(strategy.reconstructed_count ?? 0) > 0 && <div>{strategy.reconstructed_count} 条历史补录</div>}
        {strategy.incomplete > 0 && <div>{strategy.incomplete} 条已结束记录数据不足，未计入胜率</div>}
        {strategy.last_run_status === 'error' && !strategy.message && <div>计算失败，请查看后端错误状态并重试</div>}
        {!strategy.message && strategy.last_run_status !== 'error' && strategy.incomplete === 0
          && !(strategy.observation_count ?? 0) && !(strategy.reconstructed_count ?? 0)
          && strategy.review_mode !== 'observation' && strategy.last_run_status !== 'ok' && <span className="text-muted">—</span>}
      </td>
    </tr>
  )
}

function StatusBadge({ status }: { status: StrategyReviewPickStatus }) {
  const className = status === 'observing'
    ? 'border-accent/30 bg-accent/10 text-accent'
    : status === 'closed'
      ? 'border-border bg-elevated text-secondary'
      : status === 'unfilled'
        ? 'border-warning/30 bg-warning/10 text-warning'
        : 'border-border/70 bg-base text-muted'
  return <span className={cn('inline-flex whitespace-nowrap rounded-full border px-2 py-0.5 text-[10px]', className)}>{STATUS_LABEL[status]}</span>
}

function rulesLabel(pick: StrategyReviewPick) {
  const rules = pick.rules
  const parts: string[] = []
  if (rules.max_hold_days != null) parts.push(`最多 ${rules.max_hold_days} 个交易日`)
  if (rules.stop_loss != null) parts.push(`止损 ${fmtPct(-Math.abs(rules.stop_loss))}`)
  if (rules.take_profit != null) parts.push(`止盈 ${fmtPct(rules.take_profit)}`)
  if (rules.trailing_stop != null) parts.push(`移动止损 ${fmtPct(rules.trailing_stop)}`)
  if (rules.trailing_take_profit_activate != null && rules.trailing_take_profit_drawdown != null) {
    parts.push(`浮盈 ${fmtPct(rules.trailing_take_profit_activate)} 后回撤 ${fmtPct(rules.trailing_take_profit_drawdown)} 止盈`)
  }
  if (rules.exit_signals.length > 0) parts.push(`${rules.exit_signals.length} 个出场信号`)
  else if (rules.native_exit) parts.push('策略内置卖点')
  return parts.length ? parts.join(' · ') : '未配置退出规则'
}

const OBSERVATION_LABEL: Record<string, string> = {
  entry: '开盘入场',
  hold: '持有跟踪',
  signal_unavailable: '卖点数据缺失',
  signal_exit_scheduled: '卖点确认，待出场',
  max_hold_scheduled: '到达持有期限，待出场',
  pending_exit_blocked_limit_down: '跌停，出场延后',
  suspended: '停牌',
  missing_bar: '日线缺失',
}

function eventLabel(event: string | null) {
  if (!event) return '持有跟踪'
  return OBSERVATION_LABEL[event] ?? EXIT_REASON_LABEL[event] ?? '日线跟踪'
}

function ObservationTimeline({ pickId }: { pickId: number }) {
  const query = useQuery({
    queryKey: QK.strategyReviewObservations(pickId),
    queryFn: () => api.strategyReviewObservations(pickId),
    staleTime: 60_000,
  })

  if (query.isPending) return <div className="py-4 text-center text-xs text-muted">正在读取每日跟踪记录…</div>
  if (query.isError) return <div className="py-3 text-xs text-danger" role="alert">跟踪记录加载失败：{query.error.message}</div>
  if (query.data.items.length === 0) return <div className="py-4 text-center text-xs text-muted">暂无入场后的日线跟踪记录。</div>

  return (
    <div className="overflow-x-auto rounded-lg border border-border/70">
      <table className="w-full min-w-[700px] text-left text-[10px]">
        <thead className="bg-elevated/60 text-muted">
          <tr>
            <th className="px-3 py-2 font-medium">交易日</th>
            <th className="px-3 py-2 text-right font-medium">开盘</th>
            <th className="px-3 py-2 text-right font-medium">最高</th>
            <th className="px-3 py-2 text-right font-medium">最低</th>
            <th className="px-3 py-2 text-right font-medium">收盘</th>
            <th className="px-3 py-2 text-right font-medium">区间收益</th>
            <th className="px-3 py-2 text-right font-medium">止损 / 目标价</th>
            <th className="px-3 py-2 text-right font-medium">记录</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border/60">
          {query.data.items.map(item => <ObservationRow key={item.date} item={item} />)}
        </tbody>
      </table>
    </div>
  )
}

function ObservationRow({ item }: { item: StrategyReviewObservation }) {
  const label = eventLabel(item.event)
  const ended = item.event != null && item.event !== 'hold' && item.event !== 'entry'
  return (
    <tr className="text-secondary">
      <td className="whitespace-nowrap px-3 py-2 text-foreground">{item.date}</td>
      <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtPrice(item.open)}</td>
      <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtPrice(item.high)}</td>
      <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtPrice(item.low)}</td>
      <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtPrice(item.close)}</td>
      <td className={cn('px-3 py-2 text-right font-mono tabular-nums', priceColorClass(item.return_pct))}>{fmtPct(item.return_pct)}</td>
      <td className="whitespace-nowrap px-3 py-2 text-right font-mono tabular-nums">
        {fmtPrice(item.stop_price)} / {fmtPrice(item.target_price)}
      </td>
      <td className="whitespace-nowrap px-3 py-2 text-right">
        <span className={cn(ended ? 'text-warning' : 'text-muted')}>{label}</span>
      </td>
    </tr>
  )
}

function PickDetails({ pick }: { pick: StrategyReviewPick }) {
  return (
    <div className="space-y-3 border-t border-border/70 px-3 py-3 sm:px-4">
      {pick.issue && (
        <div className="flex items-start gap-2 rounded-md border border-warning/25 bg-warning/8 px-3 py-2 text-[11px] leading-5 text-warning">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />{pick.issue}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-secondary">
        <span className="mr-1 text-muted">本条跟踪规则</span>
        {rulesLabel(pick)}
      </div>
      {pick.exit_reason && (
        <div className="text-[11px] text-secondary">
          <span className="mr-2 text-muted">结束原因</span><span className="text-foreground">{EXIT_REASON_LABEL[pick.exit_reason] ?? '策略已结束跟踪'}</span>
          {pick.exit_date && <span className="ml-2 text-muted">{pick.exit_date} · {fmtPrice(pick.exit_price)}</span>}
        </div>
      )}
      <ObservationTimeline pickId={pick.id} />
    </div>
  )
}

function PickRow({ pick, expanded, onToggle }: {
  pick: StrategyReviewPick
  expanded: boolean
  onToggle: () => void
}) {
  const observationOnly = pick.rules.observation_only === true
  const entryLabel = pick.entry_price == null ? pick.status === 'pending' ? '待次日入场' : '—' : `${pick.entry_date ?? '—'} · ${fmtPrice(pick.entry_price)}`
  const latestLabel = pick.status === 'closed' ? fmtPrice(pick.exit_price) : fmtPrice(pick.last_price)
  return (
    <>
      <tr className={cn('border-b border-border/60 transition-colors hover:bg-elevated/30', expanded && 'bg-elevated/20')}>
        <td className="whitespace-nowrap px-3 py-2.5 text-[11px] text-secondary">{pick.signal_date}</td>
        <td className="max-w-[150px] px-3 py-2.5">
          <div className="truncate text-[11px] text-foreground" title={pick.strategy_name}>{pick.strategy_name}</div>
          <div className="mt-0.5 truncate font-mono text-[9px] text-muted" title={pick.strategy_id}>{pick.strategy_id}</div>
          <div className="mt-1 flex flex-wrap gap-1">
            <span className={cn('rounded px-1 py-0.5 text-[9px]', observationOnly ? 'bg-accent/10 text-accent' : 'bg-elevated text-muted')}>
              {observationOnly ? '观察参考' : '交易规则'}
            </span>
            {pick.rules.reconstructed && <span className="rounded bg-warning/10 px-1 py-0.5 text-[9px] text-warning">历史补录</span>}
          </div>
        </td>
        <td className="px-3 py-2.5">
          <button
            type="button"
            className="text-left"
            onClick={() => openStockPreview({ symbol: pick.symbol, name: pick.name })}
            title={`查看 ${pick.name || pick.symbol} 详情`}
          >
            <span className="block whitespace-nowrap text-[11px] font-medium text-foreground hover:text-accent">{pick.name || pick.symbol}</span>
            <span className="mt-0.5 block font-mono text-[9px] text-muted">{pick.symbol}</span>
          </button>
        </td>
        <td className="px-3 py-2.5"><StatusBadge status={pick.status} /></td>
        <td className="whitespace-nowrap px-3 py-2.5 text-[10px] text-secondary">{entryLabel}</td>
        <td className="whitespace-nowrap px-3 py-2.5 text-right">
          <div className={cn('font-mono text-[11px] font-medium tabular-nums', priceColorClass(pick.return_pct))}>{fmtPct(pick.return_pct)}</div>
          <div className="mt-0.5 text-[9px] text-muted">{observationOnly ? '参考收益' : '毛收益'} · {latestLabel}{pick.status === 'closed' ? ' 退出' : ' 最新'}</div>
        </td>
        <td className="px-3 py-2.5 text-right font-mono text-[10px] tabular-nums text-secondary">{fmtPrice(pick.stop_price)}</td>
        <td className="px-3 py-2.5 text-right font-mono text-[10px] tabular-nums text-secondary">{fmtPrice(pick.target_price)}</td>
        <td className="whitespace-nowrap px-3 py-2.5 text-right">
          <div className="font-mono text-[11px] tabular-nums text-foreground">{pick.hold_days}</div>
          <div className="text-[9px] text-muted">{observationOnly ? '观察日' : '交易日'}</div>
        </td>
        <td className="px-2 py-2.5 text-right">
          <button
            type="button"
            aria-expanded={expanded}
            aria-label={`${expanded ? '收起' : '查看'} ${pick.name || pick.symbol} 的跟踪详情`}
            className="rounded p-1.5 text-muted hover:bg-elevated hover:text-foreground"
            onClick={onToggle}
          >
            <ChevronDown className={cn('h-4 w-4 transition-transform', expanded && 'rotate-180')} />
          </button>
        </td>
      </tr>
      {expanded && <tr className="border-b border-border bg-base/60"><td colSpan={PICK_COLUMNS.length + 1} className="p-0"><PickDetails pick={pick} /></td></tr>}
    </>
  )
}

export function StrategyReviewPage() {
  const qc = useQueryClient()
  const [strategyId, setStrategyId] = useState('')
  const [strategySearch, setStrategySearch] = useState('')
  const [reviewMode, setReviewMode] = useState<'' | 'trade' | 'observation'>('')
  const [signalDate, setSignalDate] = useState('')
  const [status, setStatus] = useState<'' | StrategyReviewPickStatus>('')
  const [offset, setOffset] = useState(0)
  const [expandedPickId, setExpandedPickId] = useState<number | null>(null)
  const [strategySort, setStrategySort] = useState<Sort<StrategySortKey>>({ key: 'last_run_date', direction: 'desc' })
  const [pickSort, setPickSort] = useState(DEFAULT_PICK_SORT)

  const strategiesQuery = useQuery({
    queryKey: QK.strategyReviewStrategies,
    queryFn: api.strategyReviewStrategies,
    staleTime: 30_000,
    refetchInterval: 60_000,
  })
  const supplement = useMutation({
    mutationFn: api.strategyReviewRefresh,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: QK.strategyReviewStrategies })
      void qc.invalidateQueries({ queryKey: ['strategy-review', 'picks'] })
    },
  })
  const filters = {
    strategy_id: strategyId || undefined,
    signal_date: signalDate || undefined,
    status: status || undefined,
    sort_by: pickSort.key,
    sort_dir: pickSort.direction,
    limit: PAGE_SIZE,
    offset,
  }
  const picksQuery = useQuery({
    queryKey: QK.strategyReviewPicks(filters),
    queryFn: () => api.strategyReviewPicks(filters),
    staleTime: 30_000,
    refetchInterval: 60_000,
  })

  const strategies = strategiesQuery.data?.strategies ?? []
  const orderedStrategies = useMemo(() => {
    const read = STRATEGY_SORT[strategySort.key]
    const search = strategySearch.trim().toLocaleLowerCase()
    return strategies.filter(row => {
      const modeMatches = !reviewMode || (row.review_mode ?? 'trade') === reviewMode
      const searchMatches = !search || `${row.name} ${row.strategy_id}`.toLocaleLowerCase().includes(search)
      return modeMatches && searchMatches
    }).sort((left, right) => {
      const a = read(left)
      const b = read(right)
      if (a == null) return b == null ? 0 : 1
      if (b == null) return -1
      const order = typeof a === 'number' && typeof b === 'number' ? a - b : NAME_ORDER.compare(String(a), String(b))
      return strategySort.direction === 'asc' ? order : -order
    })
  }, [strategies, strategySort, strategySearch, reviewMode])
  const picks = picksQuery.data?.items ?? []
  const total = picksQuery.data?.total ?? 0
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const pageNumber = Math.floor(offset / PAGE_SIZE) + 1
  const summary = useMemo(() => strategies.reduce((acc, item) => {
    const settled = item.wins + item.losses + item.flat
    return {
      pending: acc.pending + item.pending,
      observing: acc.observing + item.observing,
      closed: acc.closed + item.closed,
      observations: acc.observations + (item.observation_count ?? 0),
      reconstructed: acc.reconstructed + (item.reconstructed_count ?? 0),
      settled: acc.settled + settled,
      wins: acc.wins + item.wins,
      avgReturnTotal: acc.avgReturnTotal + (item.avg_return ?? 0) * settled,
    }
  }, { pending: 0, observing: 0, observations: 0, reconstructed: 0, closed: 0, settled: 0, wins: 0, avgReturnTotal: 0 }), [strategies])
  const overallWinRate = summary.settled > 0 ? summary.wins / summary.settled : null
  const overallAvgReturn = summary.settled > 0 ? summary.avgReturnTotal / summary.settled : null
  const refresh = () => { void Promise.all([strategiesQuery.refetch(), picksQuery.refetch()]) }

  const changeStrategy = (value: string) => { setStrategyId(value); setOffset(0); setExpandedPickId(null) }
  const changeDate = (value: string) => { setSignalDate(value); setOffset(0); setExpandedPickId(null) }
  const changeStatus = (value: '' | StrategyReviewPickStatus) => { setStatus(value); setOffset(0); setExpandedPickId(null) }
  const changePickSort = (key: StrategyReviewPickSort, first: SortDirection) => {
    setPickSort(value => nextSort(value, key, first))
    setOffset(0)
    setExpandedPickId(null)
  }

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden">
      <PageHeader
        title="策略复盘"
        subtitle="每日策略信号 · 次日入场 · 多交易日止盈止损跟踪"
        right={(
          <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => supplement.mutate()}
            disabled={supplement.isPending || strategiesQuery.data?.collecting}
            title="补录最近已确认的交易日和从上次记录后遗漏的日期"
            className="inline-flex shrink-0 items-center gap-1.5 rounded-btn bg-accent px-3 py-1.5 text-[11px] text-white transition-colors hover:bg-accent/90 disabled:opacity-50"
          >
            <RefreshCw className={cn('h-3.5 w-3.5', supplement.isPending && 'animate-spin')} />
            {supplement.isPending ? '已排队…' : '补录最近交易日'}
          </button>
          <button
            type="button"
            onClick={refresh}
            disabled={strategiesQuery.isFetching || picksQuery.isFetching}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-btn border border-border px-3 py-1.5 text-[11px] text-secondary transition-colors hover:bg-elevated hover:text-foreground disabled:opacity-50"
          >
            <RefreshCw className={cn('h-3.5 w-3.5', (strategiesQuery.isFetching || picksQuery.isFetching) && 'animate-spin')} />刷新
          </button>
          </div>
        )}
      />

      <main className="min-h-0 flex-1 overflow-y-auto px-4 py-4 sm:px-5">
        <div className="mx-auto flex max-w-[1500px] flex-col gap-4">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-accent/20 bg-accent/5 px-3 py-2 text-[10px] leading-4 text-secondary">
            <Activity className="h-3.5 w-3.5 shrink-0 text-accent" />
            已支持策略逐日复盘，收盘确认后按次日开盘与策略退出规则跟踪；观察型策略独立统计参考表现。
            {strategiesQuery.data?.as_of && <span className="ml-auto whitespace-nowrap text-muted">已记录至 {strategiesQuery.data.as_of}</span>}
          </div>
          {(strategiesQuery.data?.coverage || strategiesQuery.data?.target_date) && <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-border bg-surface px-3 py-2 text-[10px] text-secondary">
            <span>最近交易日 {strategiesQuery.data?.target_date ?? '—'}</span>
            {strategiesQuery.data?.coverage && <>
              <span>完成 {strategiesQuery.data.coverage.completed}/{strategiesQuery.data.coverage.total}</span>
              <span>失败 {strategiesQuery.data.coverage.failed}</span>
              <span>等待 {strategiesQuery.data.coverage.waiting}</span>
              <span>有选股 {strategiesQuery.data.coverage.with_picks}</span>
            </>}
            {strategiesQuery.data?.collecting && <span role="status" className="text-accent">正在补录</span>}
          </div>}
          {strategiesQuery.data?.message && <p className="text-xs text-warning">{strategiesQuery.data.message}</p>}
          {supplement.isError && <p role="alert" className="text-xs text-danger">补录失败：{supplement.error.message}</p>}
          {supplement.isSuccess && <p role="status" className="text-xs text-accent">最近交易日已加入复盘队列，结果会自动刷新。</p>}

          <dl aria-label="策略复盘汇总" className="grid grid-cols-2 gap-px overflow-hidden rounded-btn border border-border bg-surface sm:grid-cols-4">
            <SummaryMetric label="当前策略总数" value={strategiesQuery.isPending ? '—' : String(strategies.filter(item => item.availability !== 'archived').length)} caption={`规则复盘 ${strategies.filter(item => (item.review_mode ?? 'trade') === 'trade' && item.availability !== 'archived').length} · 观察 ${strategies.filter(item => item.review_mode === 'observation').length}`} />
            <SummaryMetric label="待入场 / 跟踪中" value={strategiesQuery.isPending ? '—' : String(summary.pending + summary.observing)} caption={`待入场 ${summary.pending} · 持有 ${summary.observing} · 观察 ${summary.observations}`} />
            <SummaryMetric label="已结束记录" value={strategiesQuery.isPending ? '—' : String(summary.closed)} caption={`规则均值 ${fmtPct(overallAvgReturn)} · 历史补录 ${summary.reconstructed} 条（不计入胜率）`} />
            <SummaryMetric label="整体胜率" value={strategiesQuery.isPending ? '—' : fmtPct(overallWinRate)} caption={`盈利 ${summary.wins} / 有效结算 ${summary.settled} · 观察 ${summary.observations}`} valueClass={priceColorClass(overallWinRate)} />
          </dl>

          <section className="rounded-card border border-border bg-surface p-3 sm:p-4" aria-labelledby="strategy-performance-title">
            <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
              <div>
                <h2 id="strategy-performance-title" className="text-sm font-semibold text-foreground">策略表现</h2>
                <p className="mt-0.5 text-[10px] text-muted">点击表头排序，点击策略名筛选下方信号。</p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <label className="relative">
                  <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
                  <input aria-label="搜索所有复盘策略" placeholder="搜索策略名称或ID" value={strategySearch}
                    onChange={event => setStrategySearch(event.target.value)}
                    className="h-8 w-44 rounded-md border border-border bg-base pl-7 pr-2 text-[10px] text-secondary outline-none focus:border-accent/50" />
                </label>
                <select aria-label="复盘策略类型" value={reviewMode} onChange={event => setReviewMode(event.target.value as typeof reviewMode)}
                  className="h-8 rounded-md border border-border bg-base px-2 text-[10px] text-secondary">
                  <option value="">全部策略</option><option value="trade">实盘规则复盘</option><option value="observation">观察策略复盘</option>
                </select>
                {strategyId && <button type="button" className="text-[10px] text-accent hover:underline" onClick={() => changeStrategy('')}>清除策略筛选</button>}
              </div>
            </div>
            {strategiesQuery.isPending ? (
              <div className="h-20 animate-pulse rounded-btn bg-elevated/50" role="status" aria-label="正在读取策略统计" />
            ) : strategiesQuery.isError ? (
              <ErrorState title="策略统计暂不可用" hint={strategiesQuery.error.message} retrying={strategiesQuery.isFetching} onRetry={() => void strategiesQuery.refetch()} />
            ) : strategies.length === 0 ? (
              <EmptyState icon={Layers3} title="暂无可复盘的策略" hint="导入 A 股策略后，收盘确认的选股信号会自动进入跟踪。" />
            ) : (
              <div className="max-h-[410px] overflow-auto rounded-btn border border-border/70">
                <table aria-labelledby="strategy-performance-title" className="w-full min-w-[890px] text-left text-[11px] text-secondary">
                  <thead className="sticky top-0 z-10 bg-elevated text-[10px] text-muted"><tr>
                    {STRATEGY_COLUMNS.map(column => <SortHeader key={column.key} column={column} sort={strategySort}
                      onSort={(key, first) => setStrategySort(value => nextSort(value, key, first))} />)}
                    <th scope="col" className="px-3 py-2.5 font-medium">复盘说明</th>
                  </tr></thead>
                  <tbody>
                    {orderedStrategies.map(strategy => <StrategyPerformanceRow key={strategy.strategy_id} strategy={strategy}
                      selected={strategyId === strategy.strategy_id}
                      onSelect={() => changeStrategy(strategyId === strategy.strategy_id ? '' : strategy.strategy_id)} />)}
                    {orderedStrategies.length === 0 && <tr><td colSpan={STRATEGY_COLUMNS.length + 1} className="px-3 py-6 text-center text-xs text-muted">当前筛选没有匹配策略</td></tr>}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="overflow-hidden rounded-card border border-border bg-surface" aria-labelledby="daily-picks-title">
            <div className="flex flex-wrap items-end justify-between gap-3 border-b border-border px-3 py-3 sm:px-4">
              <div>
                <h2 id="daily-picks-title" className="text-sm font-semibold text-foreground">每日信号与持有跟踪</h2>
                <p className="mt-0.5 text-[10px] text-muted">展开记录查看逐日 OHLC、止损/目标价变化与结束原因。</p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <label className="relative">
                  <span className="sr-only">按信号日筛选</span>
                  <CalendarDays className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
                  <input
                    aria-label="按信号日筛选"
                    type="date"
                    value={signalDate}
                    onChange={event => changeDate(event.target.value)}
                    className="h-8 rounded-md border border-border bg-base pl-7 pr-2 text-[10px] text-secondary outline-none focus:border-accent/50"
                  />
                </label>
                <label>
                  <span className="sr-only">按状态筛选</span>
                  <select
                    aria-label="按状态筛选"
                    value={status}
                    onChange={event => changeStatus(event.target.value as '' | StrategyReviewPickStatus)}
                    className="h-8 rounded-md border border-border bg-base px-2 text-[10px] text-secondary outline-none focus:border-accent/50"
                  >
                    {FILTER_STATUSES.map(option => <option key={option.value || 'all'} value={option.value}>{option.label}</option>)}
                  </select>
                </label>
                <label>
                  <span className="sr-only">按策略筛选</span>
                  <select
                    aria-label="按策略筛选"
                    value={strategyId}
                    onChange={event => changeStrategy(event.target.value)}
                    className="h-8 max-w-[180px] rounded-md border border-border bg-base px-2 text-[10px] text-secondary outline-none focus:border-accent/50"
                  >
                    <option value="">全部策略</option>
                    {strategies.map(strategy => <option key={strategy.strategy_id} value={strategy.strategy_id}>{strategy.name || strategy.strategy_id}</option>)}
                  </select>
                </label>
              </div>
            </div>

            <div className="max-h-[60vh] overflow-auto">
              <table aria-labelledby="daily-picks-title" aria-busy={picksQuery.isPending} className="w-full min-w-[1000px] text-left">
                <thead className="sticky top-0 z-10 bg-elevated text-[10px] text-muted"><tr>
                  {PICK_COLUMNS.map(column => <SortHeader key={column.key} column={column} sort={pickSort} onSort={changePickSort} />)}
                  <th scope="col" className="px-2 py-2.5"><span className="sr-only">跟踪详情</span></th>
                </tr></thead>
                <tbody>
                  {picksQuery.isSuccess && picks.map(pick => <PickRow key={pick.id} pick={pick}
                    expanded={expandedPickId === pick.id}
                    onToggle={() => setExpandedPickId(expandedPickId === pick.id ? null : pick.id)} />)}
                </tbody>
              </table>
            </div>
            {picksQuery.isPending ? (
              <div role="status" className="py-5 text-center text-xs text-muted">正在读取每日信号…</div>
            ) : picksQuery.isError ? (
              <ErrorState title="策略信号加载失败" hint={picksQuery.error.message} retrying={picksQuery.isFetching} onRetry={() => void picksQuery.refetch()} />
            ) : picks.length === 0 ? (
              <EmptyState icon={Check} title="当前筛选下没有信号记录" hint="历史跟踪从功能启用后开始积累。可清除日期或状态筛选查看其他记录。" />
            ) : (
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-3 py-2.5 text-[10px] text-muted sm:px-4">
                <span>共 {total.toLocaleString('zh-CN')} 条 · 第 {pageNumber} / {pageCount} 页</span>
                <div className="flex items-center gap-1.5">
                  <button type="button" disabled={offset === 0 || picksQuery.isFetching} onClick={() => { setOffset(Math.max(0, offset - PAGE_SIZE)); setExpandedPickId(null) }} className="rounded-md border border-border px-2.5 py-1 text-secondary hover:bg-elevated disabled:cursor-not-allowed disabled:opacity-40">上一页</button>
                  <button type="button" disabled={pageNumber >= pageCount || picksQuery.isFetching} onClick={() => { setOffset(offset + PAGE_SIZE); setExpandedPickId(null) }} className="rounded-md border border-border px-2.5 py-1 text-secondary hover:bg-elevated disabled:cursor-not-allowed disabled:opacity-40">下一页</button>
                </div>
              </div>
            )}
          </section>
        </div>
      </main>
    </div>
  )
}
