import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Bell, ScanLine } from 'lucide-react'
import { Link } from 'react-router-dom'
import { openStockPreview } from '@/extensions/stockPreview'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { EXIT_SYMBOL, ExitReminder, type ExitCandidate } from './ExitReminder'

const TACTICS = [
  { id: 'book_tactics_c1_keypoint_daily', description: '近期创高后连续走弱，用日线最高价核对是否触及前高突破阈值。', name: '关键点买入', timeframe: '1d', rule: 'C1' },
  { id: 'book_tactics_c2_opening_gap_30m', description: '高开后观察完整的开盘 30 分钟，再识别区间突破。', name: '开盘 30 分钟突破', timeframe: '1m', rule: 'C2' },
  { id: 'book_tactics_c3_tail_breakout', description: '正市最后 45 分钟识别向上突破，整理窗口按实际交易分钟计。', name: '尾市突破', timeframe: '1m', rule: 'C3' },
] as const

type Tactic = typeof TACTICS[number]

type CandidateRow = {
  symbol: string
  name?: string
  last_datetime?: unknown
  trigger_price?: unknown
  raw_entry_trigger?: unknown
  protection_price?: unknown
  raw_protection_price?: unknown
  protection_basis?: unknown
  entry_reasons?: unknown
  market_position?: {
    price?: unknown
    as_of?: unknown
    source?: unknown
    state?: unknown
    distance_pct?: unknown
  }
}

function validPrice(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null
}

function priceText(value: unknown): string | null {
  const price = validPrice(value)
  return price === null ? null : price.toFixed(4)
}

function datePart(value: unknown): string | null {
  return typeof value === 'string' ? value.match(/^(\d{4}-\d{2}-\d{2})/)?.[1] ?? null : null
}

function snapshotTime(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.replace('T', ' ') : null
}

const POSITION_LABELS: Record<string, string> = {
  above_trigger: '最新价高于触发参考',
  at_trigger: '最新价触及触发参考',
  below_trigger: '最新价低于触发参考',
  at_or_below_stop: '最新价到达或低于保护位',
  unverified_levels: '触发位与保护位关系未验证',
}

function CandidateCard({ row, scanDate, timeframe, onOpen, onAddReminder }: {
  row: CandidateRow
  scanDate: string | null
  timeframe?: Tactic['timeframe']
  onOpen: () => void
  onAddReminder: () => void
}) {
  const position = row.market_position
  const latestPrice = priceText(position?.price)
  const rawTrigger = priceText(row.raw_entry_trigger)
  const adjustedTrigger = priceText(row.trigger_price)
  const rawProtection = priceText(row.raw_protection_price)
  const adjustedProtection = priceText(row.protection_price)
  const quoteDate = datePart(position?.as_of)
  const dateMismatch = !!(scanDate && quoteDate && scanDate !== quoteDate)
  const state = typeof position?.state === 'string' ? POSITION_LABELS[position.state] : undefined
  const source = position?.source === 'minute' ? '分钟行情' : position?.source === 'daily' ? '日线行情' : null
  const distance = typeof position?.distance_pct === 'number' && Number.isFinite(position.distance_pct)
    ? `${position.distance_pct > 0 ? '+' : ''}${position.distance_pct.toFixed(2)}%` : null
  const reasons = Array.isArray(row.entry_reasons)
    ? row.entry_reasons.filter((reason): reason is string => typeof reason === 'string' && !!reason.trim()) : []
  const time = snapshotTime(row.last_datetime)

  return <li className="min-w-0 rounded-btn border border-border bg-surface p-3">
    <div className="flex items-start justify-between gap-2">
      <button type="button" onClick={onOpen}
        className="min-w-0 flex-1 rounded-btn text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent">
        <span className="block truncate text-sm font-semibold text-foreground">
          {row.name || row.symbol} <span className="text-xs font-normal text-muted">{row.name ? row.symbol : ''}</span>
        </span>
        <span className="mt-0.5 block text-xs text-muted">
          {time ? `触发时点 ${time}` : scanDate && timeframe === '1d' ? `日线信号 ${scanDate}` : '触发时点未提供'}
        </span>
      </button>
      {EXIT_SYMBOL.test(row.symbol) &&
        <button type="button" aria-label={`为${row.name || row.symbol}添加出场提醒`} title="出场提醒"
          className="inline-flex shrink-0 items-center gap-1 rounded-btn border border-border px-2 py-1.5 text-xs text-accent hover:bg-elevated"
          onClick={onAddReminder}>
          <Bell aria-hidden className="h-3.5 w-3.5" />提醒
        </button>}
    </div>

    <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
      <div className="rounded-btn bg-elevated/60 px-2.5 py-2">
        <p className="text-[11px] font-medium text-muted">买入触发参考</p>
        {rawTrigger
          ? <p className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">未复权 {rawTrigger}</p>
          : <p className="mt-0.5 text-sm text-muted">未复权触发价缺失</p>}
        {adjustedTrigger && <p className="mt-0.5 text-xs tabular-nums text-secondary">前复权策略参考 {adjustedTrigger}</p>}
      </div>
      <div className="rounded-btn bg-elevated/60 px-2.5 py-2">
        <p className="text-[11px] font-medium text-muted">最近行情</p>
        {latestPrice
          ? <p className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">{latestPrice}</p>
          : <p className="mt-0.5 text-sm text-muted">暂无可用行情</p>}
        <p className="mt-0.5 text-xs text-secondary">
          {[source, snapshotTime(position?.as_of)].filter(Boolean).join(' · ') || '行情来源或时间未提供'}
        </p>
        {dateMismatch
          ? <p className="mt-1 text-xs text-warning">行情交易日与扫描快照不一致，状态待核对</p>
          : <p className={`mt-1 text-xs ${position && !state ? 'text-warning' : 'text-secondary'}`}>
              {state ?? (position ? '触发位与保护位关系未验证' : '暂无行情，触发位关系未验证')}
              {distance && <span className="ml-1 tabular-nums">较触发价 {distance}</span>}
            </p>}
      </div>
    </div>

    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted">
      {rawProtection
        ? <span>未复权保护位 {rawProtection}</span>
        : adjustedProtection && <span>前复权保护参考 {adjustedProtection}</span>}
      {typeof row.protection_basis === 'string' && row.protection_basis && <span>{row.protection_basis}</span>}
    </div>
    {reasons.length > 0
      ? <div className="mt-2 border-t border-border pt-2">
          <p className="text-[11px] font-medium text-muted">入场理由</p>
          <ul aria-label={`${row.name || row.symbol}入场证据`} className="mt-1 space-y-0.5 text-xs leading-relaxed text-secondary">
            {reasons.map((reason, index) => <li key={`${index}-${reason}`}>· {reason}</li>)}
          </ul>
        </div>
      : <p className="mt-2 border-t border-border pt-2 text-xs text-muted">暂无入场证据说明</p>}
  </li>
}

export function TacticsScan() {
  const client = useQueryClient()
  const [exitCandidate, setExitCandidate] = useState<ExitCandidate | null>(null)
  const strategies = useQuery({
    queryKey: QK.screenerStrategies('stock', 'all'),
    queryFn: () => api.screenerStrategies('stock', 'all'), retry: false, staleTime: 60_000,
  })
  const pool = useQuery({ queryKey: QK.strategyPool, queryFn: ({ signal }) => api.strategyPoolSnapshot(signal), retry: false, staleTime: 60_000 })
  const scan = useMutation({
    mutationFn: (strategy: Tactic) => api.screenerRunPreset(strategy.id, undefined, undefined, undefined, 'stock', strategy.timeframe),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['screener-cached'] }),
  })
  const available = new Set(strategies.data?.presets.map(strategy => strategy.id))
  const result = scan.data

  return (
    <section aria-labelledby="book-tactics-title" className="rounded-card border border-border bg-surface p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="book-tactics-title" className="font-semibold text-foreground">A 股战术扫描</h2>
        <div className="flex flex-wrap gap-x-3">
          <Link to="/trading-system" className="text-sm text-accent hover:underline">交易体系</Link>
          <Link to="/screener" className="text-sm text-accent hover:underline">打开策略库</Link>
        </div>
      </div>
      <p className="mt-1 text-sm leading-relaxed text-secondary">使用最近可用的本地行情，结果标注所用交易日。分钟时间窗按 A 股连续交易时段换算，出场提醒使用未复权价。</p>
      <div className="mt-3 grid gap-2 lg:grid-cols-3">
        {TACTICS.map(tactic => {
          const archived = pool.data?.meta[tactic.id]?.archived
          const pending = scan.isPending && scan.variables?.id === tactic.id
          const status = strategies.isError || pool.isError ? '策略状态读取失败' : strategies.isPending || pool.isPending ? '读取策略状态'
            : archived ? '已归档' : !available.has(tactic.id) ? '尚未安装' : null
          return <article key={tactic.id} className="flex min-w-0 flex-col rounded-btn border border-border p-3">
            <div className="flex flex-wrap items-baseline justify-between gap-x-2">
              <h3 className="text-sm font-medium text-foreground">{tactic.name}</h3>
              <span className="text-xs text-muted">{tactic.rule} · {tactic.timeframe === '1d' ? '日线' : '分钟'}</span>
            </div>
            <p className="mb-3 mt-1 flex-1 text-xs leading-relaxed text-secondary">{tactic.description}</p>
            <button type="button" disabled={!!status || scan.isPending} onClick={() => scan.mutate(tactic)}
              aria-label={`扫描${tactic.name}`}
              className="inline-flex w-fit items-center gap-1.5 rounded-btn border border-border px-2.5 py-1.5 text-xs text-accent disabled:text-muted">
              <ScanLine className="h-3.5 w-3.5" aria-hidden />{status ?? (pending ? '扫描中…' : '运行扫描')}
            </button>
          </article>
        })}
      </div>
      {(strategies.isError || pool.isError) &&
        <button type="button" onClick={() => { void strategies.refetch(); void pool.refetch() }} className="mt-3 text-sm text-accent">重新读取策略状态</button>}
      {scan.isError && <p role="alert" className="mt-3 text-sm text-danger">{scan.error.message}</p>}
      {result && <section aria-label="战术扫描结果" className="mt-4 border-t border-border pt-3">
        <p role="status" className="text-sm text-secondary">{scan.variables?.name} · 扫描快照 {result.as_of || '无可用行情日期'} · 命中 {result.total.toLocaleString('zh-CN')} 只</p>
        <p className="mt-1 text-xs leading-relaxed text-muted">触发参考是策略识别信号的价位。最近行情和状态以卡片标注的时间为准。</p>
        {result.total === 0 && scan.variables?.timeframe === '1m' &&
          <p className="mt-1 text-xs text-muted">分钟线缺段或日期不匹配时，该战术跳过计算。</p>}
        {result.total === 0 && <p className="mt-3 rounded-btn border border-border px-3 py-4 text-center text-sm text-muted">当前扫描快照没有命中候选</p>}
        {result.rows.length > 0 && <ul aria-label="短线候选卡片" className="mt-3 grid max-h-[min(70vh,48rem)] grid-cols-1 gap-2 overflow-y-auto pr-1 sm:grid-cols-2 2xl:grid-cols-3">
          {result.rows.map((row: CandidateRow) => <CandidateCard key={row.symbol}
            row={row} scanDate={datePart(result.as_of)} timeframe={scan.variables?.timeframe}
            onOpen={() => openStockPreview({ symbol: row.symbol, name: row.name })}
            onAddReminder={() => setExitCandidate({
              symbol: row.symbol, name: row.name, protection_price: row.protection_price,
              raw_protection_price: row.raw_protection_price,
              protection_basis: typeof row.protection_basis === 'string' ? row.protection_basis : undefined,
            })} />)}
        </ul>}
      </section>}
      {exitCandidate && <ExitReminder candidate={exitCandidate} onClose={() => setExitCandidate(null)} />}
    </section>
  )
}
