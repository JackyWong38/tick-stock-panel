import { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, ChevronLeft, ChevronRight, Loader2, Lock, RefreshCw, Search } from 'lucide-react'
import { api, type IndexQuote, type KlineRow, type MarketAssetType, type MarketCatalogItem, type MinuteKlineRow } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { useCapabilities } from '@/lib/useSharedQueries'
import type { OHLC } from '@/lib/chart-types'
import { PageHeader } from '@/components/PageHeader'
import { IndexSyncFeedback } from '@/components/data/IndexSyncFeedback'
import { LightweightDaily } from '@/components/charts/LightweightDaily'
import { LightweightIntraday } from '@/components/charts/LightweightIntraday'

function defaultRange() {
  const now = new Date()
  const end = now.toISOString().slice(0, 10)
  const s = new Date(now)
  s.setMonth(s.getMonth() - 6)
  return { start: s.toISOString().slice(0, 10), end }
}

function toOHLC(rows: KlineRow[]): OHLC[] {
  return rows
    .filter(r => r?.date != null && r.open != null && r.close != null)
    .map(r => ({
      date: typeof r.date === 'string' ? r.date.slice(0, 10) : String(r.date),
      open: Number(r.open),
      high: Number(r.high),
      low: Number(r.low),
      close: Number(r.close),
      volume: Number(r.volume ?? 0),
      ma5: r.ma5 != null ? Number(r.ma5) : null,
      ma10: r.ma10 != null ? Number(r.ma10) : null,
      ma20: r.ma20 != null ? Number(r.ma20) : null,
      ma60: r.ma60 != null ? Number(r.ma60) : null,
      macd_dif: r.macd_dif != null ? Number(r.macd_dif) : null,
      macd_dea: r.macd_dea != null ? Number(r.macd_dea) : null,
      macd_hist: r.macd_hist != null ? Number(r.macd_hist) : null,
      rsi_6: r.rsi_6 != null ? Number(r.rsi_6) : null,
      rsi_14: r.rsi_14 != null ? Number(r.rsi_14) : null,
      rsi_24: r.rsi_24 != null ? Number(r.rsi_24) : null,
      kdj_k: r.kdj_k != null ? Number(r.kdj_k) : null,
      kdj_d: r.kdj_d != null ? Number(r.kdj_d) : null,
      kdj_j: r.kdj_j != null ? Number(r.kdj_j) : null,
      boll_upper: r.boll_upper != null ? Number(r.boll_upper) : null,
      boll_lower: r.boll_lower != null ? Number(r.boll_lower) : null,
    }))
}

function fmtPct(v: number | null | undefined) {
  if (v == null || Number.isNaN(Number(v))) return '--'
  return `${Number(v).toFixed(2)}%`
}

function fmtNum(v: number | null | undefined, digits = 2) {
  if (v == null || Number.isNaN(Number(v))) return '--'
  return Number(v).toFixed(digits)
}

const PINNED_INDEXES = [
  { symbol: '000001.SH', name: '上证指数' },
  { symbol: '399001.SZ', name: '深证成指' },
  { symbol: '399006.SZ', name: '创业板指' },
  { symbol: '000680.SH', name: '科创综指' },
]

const CATALOG_PAGE_SIZE = 30
const INDEX_FILTERS = [
  ['all', '全部指数'], ['exchange', '交易所及其他机构'], ['cn_concept', '同花顺概念'],
  ['industry', '同花顺行业'], ['region', '同花顺地域'], ['tszs', '同花顺特色'], ['other', '其他同花顺指数'],
]
const ETF_FILTERS = [['all', '全部场内ETF'], ['SH', '沪市ETF'], ['SZ', '深市ETF']]
const DAILY_SOURCE_LABELS: Record<string, string> = {
  fuyao: '同花顺', fuyao_forward: '同花顺 · 前复权',
  index_enriched: '本地', etf_enriched: '本地 · 前复权', live: 'TickFlow',
}

export function Indices() {
  return <MarketInstruments assetType="index" />
}

export function Etfs() {
  return <MarketInstruments assetType="etf" />
}

function MarketInstruments({ assetType }: { assetType: MarketAssetType }) {
  const isIndex = assetType === 'index'
  const title = isIndex ? '指数' : '场内ETF'
  const qc = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('all')
  const [page, setPage] = useState(0)
  const [range, setRange] = useState(defaultRange)
  const [selectedDate, setSelectedDate] = useState<string | null>(null)
  const [linkedPrice, setLinkedPrice] = useState<number | null>(null)

  const caps = useCapabilities()
  const catalog = useQuery({
    queryKey: QK.marketCatalog(assetType),
    queryFn: () => api.marketCatalog(assetType),
    staleTime: 5 * 60_000,
  })
  const instruments = useMemo(() => {
    const official = catalog.data?.rows ?? []
    if (!isIndex) return official
    const pinned = PINNED_INDEXES.map(p => official.find(item => item.symbol === p.symbol) ?? {
      ...p, asset_type: 'index' as const, exchange: p.symbol.slice(-2), categories: [], source: 'local' as const,
    })
    const pinnedCodes = new Set(pinned.map(item => item.symbol))
    return [...pinned, ...official.filter(item => !pinnedCodes.has(item.symbol))]
  }, [catalog.data?.rows, isIndex])
  const selectedSymbol = searchParams.get('symbol')?.trim().toUpperCase()
    || (isIndex ? instruments[0]?.symbol : instruments.find(item => item.symbol === '510300.SH')?.symbol ?? instruments[0]?.symbol)
    || ''
  const minuteSupported = selectedSymbol.endsWith('.SH') || selectedSymbol.endsWith('.SZ') || selectedSymbol.endsWith('.BJ')
  const hasMinuteCap = !!caps.data?.capabilities?.['kline.minute.batch'] && minuteSupported
  const filtered = useMemo(() => {
    const term = search.trim().toUpperCase()
    return instruments.filter(item => {
      if (term && !item.symbol.includes(term) && !item.name?.toUpperCase().includes(term)) return false
      if (category === 'all') return true
      if (category === 'exchange') return item.exchange !== 'TI'
      if (category === 'other') return item.exchange === 'TI' && item.categories.length === 0
      return item.exchange === category || item.categories.includes(category)
    })
  }, [instruments, search, category])
  const pageCount = Math.max(1, Math.ceil(filtered.length / CATALOG_PAGE_SIZE))
  const visiblePage = Math.min(page, pageCount - 1)
  const pageStart = visiblePage * CATALOG_PAGE_SIZE
  const visibleInstruments = filtered.slice(pageStart, pageStart + CATALOG_PAGE_SIZE)
  const quoteSymbols = [...new Set([
    ...visibleInstruments.map(item => item.symbol),
    ...(instruments.some(item => item.symbol === selectedSymbol) ? [selectedSymbol] : []),
  ])].sort()

  const selectIndex = (symbol: string) => {
    setSearchParams({ symbol })
  }

  const quotes = useQuery({
    queryKey: QK.indexCatalogQuotes(quoteSymbols),
    queryFn: () => api.indexCatalogQuotes(quoteSymbols),
    enabled: isIndex && quoteSymbols.length > 0,
    staleTime: 20_000,
    refetchInterval: 30_000,
  })

  const daily = useQuery({
    queryKey: QK.indexDaily(selectedSymbol, range.start, range.end, assetType),
    queryFn: () => api.indexDaily(selectedSymbol, 180, range, assetType),
    enabled: !!selectedSymbol && !!range.start && !!range.end && range.start <= range.end,
  })

  const minute = useQuery({
    queryKey: QK.indexMinute(selectedSymbol, selectedDate ?? '', assetType),
    queryFn: () => api.indexMinute(selectedSymbol, selectedDate ?? undefined, assetType),
    enabled: !!selectedSymbol && !!selectedDate && hasMinuteCap,
    retry: false,
  })

  const syncDaily = useMutation({
    mutationFn: () => api.syncIndexDaily(365),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: QK.indexQuotes })
      qc.invalidateQueries({ queryKey: QK.indexCatalogQuotes([]) })
      qc.invalidateQueries({ queryKey: ['index-daily'] })
      qc.invalidateQueries({ queryKey: QK.marketCatalog('index') })
    },
  })

  const quoteBySymbol = useMemo(() => {
    const m = new Map<string, IndexQuote>()
    for (const q of quotes.data?.rows ?? []) m.set(q.symbol, q)
    return m
  }, [quotes.data?.rows])
  const selectedQuote = isIndex ? quoteBySymbol.get(selectedSymbol) : null
  const chartRows = useMemo(() => toOHLC(daily.data?.rows ?? []), [daily.data?.rows])
  const last = chartRows.at(-1)
  const previous = chartRows.at(-2)
  const selectedQuoteValue = selectedQuote?.last_price ?? selectedQuote?.price ?? selectedQuote?.close ?? last?.close
  const selectedQuotePct = selectedQuote?.change_pct ?? selectedQuote?.pct
    ?? (last && previous && previous.close > 0 ? ((last.close - previous.close) / previous.close) * 100 : undefined)
  const selectedInfo = instruments.find(r => r.symbol === selectedSymbol) ?? daily.data?.index_info
  const minuteRows: MinuteKlineRow[] = minute.data?.symbol === selectedSymbol
    && minute.data?.date === selectedDate && daily.data?.symbol === selectedSymbol
    ? minute.data.rows : []
  const selectedIdx = selectedDate ? chartRows.findIndex(r => r.date === selectedDate) : -1
  const prevClose = selectedIdx > 0
    ? chartRows[selectedIdx - 1].close
    : chartRows.length >= 2
      ? chartRows[chartRows.length - 2].close
      : undefined

  useEffect(() => {
    setSelectedDate(null)
    setLinkedPrice(null)
  }, [selectedSymbol])

  useEffect(() => {
    if ((!selectedDate || !chartRows.some(r => r.date === selectedDate)) && chartRows.length > 0 && daily.data?.symbol === selectedSymbol) {
      setSelectedDate(chartRows[chartRows.length - 1].date)
    }
  }, [chartRows, daily.data?.symbol, selectedDate, selectedSymbol])
  const renderIndexItem = (item: MarketCatalogItem) => {
    const q = isIndex ? quoteBySymbol.get(item.symbol) : null
    const pct = q?.change_pct ?? q?.pct
    const current = q?.last_price ?? q?.price ?? q?.close
    const active = item.symbol === selectedSymbol
    const quoteHint = q?.date ? `${q.date} 收盘` : q?.source === 'fuyao_snapshot' ? '扶摇最新行情' : undefined
    return (
      <button
        key={item.symbol}
        type="button"
        onClick={() => selectIndex(item.symbol)}
        aria-pressed={active}
        className={`w-full rounded-btn px-2 py-2 text-left transition-colors ${active ? 'bg-accent/15 text-foreground' : 'hover:bg-elevated text-secondary'}`}
      >
        <div className="flex items-center justify-between gap-2">
          <span className="truncate text-xs font-medium">{item.name || item.symbol}</span>
          {pct != null ? <span title={quoteHint} className={`text-[10px] font-mono ${pct >= 0 ? 'text-bull' : 'text-bear'}`}>{fmtPct(pct)}</span>
            : isIndex && quotes.isSuccess && <span className="shrink-0 text-[10px] text-muted">暂无行情</span>}
        </div>
        <div className="mt-0.5 flex items-center justify-between text-[10px] font-mono text-muted">
          <span>{item.symbol}</span>
          {current != null && <span>{fmtNum(current)}</span>}
        </div>
      </button>
    )
  }

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col bg-base">
      <PageHeader
        title={title}
        subtitle={isIndex ? '交易所指数和同花顺板块' : '沪深交易所上市基金'}
        className="shrink-0 max-md:pl-16"
        right={isIndex && (
          <button
            type="button"
            onClick={() => syncDaily.mutate()}
            disabled={syncDaily.isPending}
            aria-busy={syncDaily.isPending}
            className="inline-flex min-h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-btn bg-accent px-2.5 text-xs font-medium text-white transition-colors hover:bg-accent/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:opacity-50 [@media(pointer:coarse)]:min-h-9"
          >
            {syncDaily.isPending ? <Loader2 aria-hidden="true" className="size-3.5 animate-spin" /> : <RefreshCw aria-hidden="true" className="size-3.5" />}
            同步指数日K
          </button>
        )}
      />

      <div className="grid min-h-0 flex-1 grid-cols-1 content-start items-start gap-3 overflow-auto p-3 md:px-5 lg:grid-cols-[17rem_minmax(0,1fr)]">
        <aside aria-label={`${title}列表`} className="rounded-card border border-border bg-surface p-3">
          <div className="relative">
            <Search aria-hidden="true" className="absolute left-2.5 top-2.5 size-3.5 text-muted" />
            <input
              type="search"
              aria-label="搜索名称或代码"
              placeholder="搜索名称或代码"
              value={search}
              onChange={e => { setSearch(e.target.value); setPage(0) }}
              className="h-9 w-full rounded-btn border border-border bg-base pl-8 pr-2 text-xs text-foreground outline-none focus:border-accent"
            />
          </div>
          <select
            aria-label="筛选分类"
            value={category}
            onChange={e => { setCategory(e.target.value); setPage(0) }}
            className="mt-2 h-8 w-full rounded-btn border border-border bg-base px-2 text-xs text-secondary"
          >
            {(isIndex ? INDEX_FILTERS : ETF_FILTERS).map(([value, label]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </select>
          <div className="mt-2 flex items-center justify-between gap-2 px-1 text-[11px] text-muted">
            <span>{catalog.isLoading ? '正在加载目录…' : `${filtered.length.toLocaleString()} / ${instruments.length.toLocaleString()} 个`}</span>
            {catalog.data?.complete === false && <span>部分目录可用</span>}
          </div>
          {catalog.isError && (
            <button type="button" onClick={() => void catalog.refetch()} className="mt-2 text-xs text-accent">
              目录加载失败，点击重试
            </button>
          )}
          <div className="mt-2 grid max-h-64 grid-cols-2 content-start gap-1 overflow-auto lg:max-h-[33rem] lg:grid-cols-1">
            {visibleInstruments.map(renderIndexItem)}
            {!catalog.isLoading && !catalog.isError && filtered.length === 0 && (
              <p className="p-2 text-xs text-muted">没有匹配的标的</p>
            )}
          </div>
          <div className="mt-2 flex items-center justify-between gap-2 border-t border-border pt-2 text-xs text-muted">
            <button type="button" aria-label="上一页" disabled={visiblePage === 0} onClick={() => setPage(visiblePage - 1)}
              className="rounded-btn p-2 hover:bg-elevated disabled:opacity-35"><ChevronLeft className="size-4" /></button>
            <span>{visiblePage + 1} / {pageCount}</span>
            <button type="button" aria-label="下一页" disabled={visiblePage + 1 >= pageCount} onClick={() => setPage(visiblePage + 1)}
              className="rounded-btn p-2 hover:bg-elevated disabled:opacity-35"><ChevronRight className="size-4" /></button>
          </div>
        </aside>

        <section aria-label={`${title}行情`} className="min-w-0 rounded-card border border-border bg-surface p-3">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <Activity className="h-4 w-4 text-accent" />
                <h2 className="truncate text-sm font-semibold text-foreground">
                  {selectedInfo?.name || selectedSymbol || '未选择标的'}
                </h2>
                {selectedSymbol && <span className="font-mono text-xs text-muted">{selectedSymbol}</span>}
                {selectedSymbol && <span className="font-mono text-xs text-foreground">{fmtNum(selectedQuoteValue)}</span>}
                {selectedSymbol && <span className={`font-mono text-xs ${Number(selectedQuotePct ?? 0) >= 0 ? 'text-bull' : 'text-bear'}`}>{fmtPct(selectedQuotePct)}</span>}
              </div>
              <div className="mt-1 text-xs text-muted">
                {last ? `${last.date} 日K · ${DAILY_SOURCE_LABELS[daily.data?.source ?? ''] ?? '--'}` : '日K'}
              </div>
            </div>
            <div className="flex min-w-0 items-center gap-2 text-xs">
              <input
                type="date"
                aria-label="日K开始日期"
                value={range.start}
                onChange={e => setRange(r => ({ ...r, start: e.target.value }))}
                className="min-w-0 rounded-btn border border-border bg-base px-2 py-1 text-secondary outline-none focus:border-accent"
              />
              <span className="text-muted">至</span>
              <input
                type="date"
                aria-label="日K结束日期"
                value={range.end}
                onChange={e => setRange(r => ({ ...r, end: e.target.value }))}
                className="min-w-0 rounded-btn border border-border bg-base px-2 py-1 text-secondary outline-none focus:border-accent"
              />
            </div>
          </div>

          {daily.isLoading && <div className="py-10 text-center text-sm text-muted">日K加载中…</div>}
          {daily.isError && <div className="py-4 text-sm text-danger">日K加载失败</div>}
          <IndexSyncFeedback result={syncDaily.data} error={syncDaily.error} />
          {!daily.isLoading && !daily.isError && chartRows.length === 0 && (
            <div className="rounded-card bg-elevated p-6 text-center text-sm text-muted">
              {selectedSymbol ? '所选日期范围内暂无日K数据。' : '从列表选择一个标的查看行情。'}
            </div>
          )}
          {chartRows.length > 0 && (
            <div className="flex flex-col gap-3 lg:flex-row lg:items-start">
              <div className="min-w-0 flex-1">
                <LightweightDaily
                  data={chartRows}
                  height={620}
                  showMA={true}
                  showInfoBar={true}
                  symbol={selectedSymbol}
                  linkedPrice={linkedPrice}
                  onDateClick={(date) => {
                    setSelectedDate(date)
                    setLinkedPrice(null)
                  }}
                  visibleBars={48}
                  activeIndicators={['vol', 'macd']}
                />
              </div>
              <div className="flex min-h-[620px] min-w-0 flex-col lg:flex-1 lg:border-l lg:border-border lg:pl-3">
                {!hasMinuteCap ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-2 text-center">
                    <Lock className="h-5 w-5 text-muted" />
                    <div className="text-xs text-secondary">
                      {minuteSupported ? '分钟K数据源不可用' : '当前分钟源未覆盖该指数'}
                    </div>
                  </div>
                ) : (
                  <>
                    {minute.isLoading && <div className="py-2 text-xs text-muted">分时加载中…</div>}
                    {minute.isError && (
                      <div role="alert" className={`flex flex-col items-center justify-center gap-2 rounded-btn text-center text-xs ${minuteRows.length ? 'bg-elevated py-2' : 'flex-1'}`}>
                        <div className="text-warning">分时加载失败。{minuteRows.length > 0 && '当前显示上次加载的数据。'}</div>
                        <div className="text-muted">{minute.error.message}</div>
                        <button type="button" onClick={() => void minute.refetch()} disabled={minute.isFetching}
                          className="rounded-btn border border-border px-2.5 py-1 text-secondary hover:text-foreground disabled:opacity-50">
                          {minute.isFetching ? '重试中…' : '重试分时'}
                        </button>
                      </div>
                    )}
                    {!minute.isLoading && !minute.isError && minuteRows.length === 0 && (
                      <div className="flex flex-1 items-center justify-center text-xs text-muted">
                        暂无分时数据
                      </div>
                    )}
                    {minuteRows.length > 0 && (
                      <LightweightIntraday
                        key={`${selectedSymbol}:${selectedDate}`}
                        symbol={selectedSymbol}
                        assetType={assetType}
                        data={minuteRows}
                        height={620}
                        prevClose={isIndex ? prevClose : undefined}
                        date={selectedDate ?? undefined}
                        showLimitLines={false}
                        showAvgLine={false}
                        onPriceHover={setLinkedPrice}
                      />
                    )}
                  </>
                )}
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
