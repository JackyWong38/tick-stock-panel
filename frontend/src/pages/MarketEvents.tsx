import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, ChevronLeft, ChevronRight, LineChart, Plus, RefreshCw, Search } from 'lucide-react'
import { PageHeader } from '@/components/PageHeader'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { api, type MarketEventDirection, type MarketEventRow, type MarketEventSource, type MarketEventStock } from '@/lib/api'

const DIRECTIONS = {
  positive: { label: '正向', style: 'bg-bull/10 text-bull' },
  negative: { label: '负向', style: 'bg-bear/10 text-bear' },
  neutral: { label: '中性', style: 'bg-elevated text-secondary' },
}
const SOURCES: Record<MarketEventSource, string> = {
  cninfo: '巨潮资讯公告', eastmoney: '东方财富公告', ths: '同花顺财经快讯',
  sina: '新浪财经快讯', manual: '手动记录',
}
const CONTROL = 'min-h-9 rounded-btn border border-border bg-base px-2.5 text-xs text-foreground focus:border-accent outline-none'
const BUTTON = 'inline-flex min-h-9 items-center justify-center gap-1.5 rounded-btn border border-border px-2.5 text-xs font-medium hover:bg-elevated disabled:opacity-40'
const FORM = { title: '', symbol: '', direction: 'neutral' as MarketEventDirection, url: '' }

function freq(value: number) {
  return `${(value * 100).toFixed(1)}%`
}

function EventCard({ event, openStock }: { event: MarketEventRow; openStock: (stock: MarketEventStock) => void }) {
  const direction = DIRECTIONS[event.direction]
  const stamp = event.published.endsWith('T00:00:00') ? event.published.slice(0, 10) : event.published.replace('T', ' ')
  const dt = stamp.length === 10 ? stamp : `${event.published}+08:00`
  return (
    <article className="flex min-w-0 flex-col rounded-card border border-border bg-surface p-4">
      <header className="min-w-0">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            <span className={`rounded-btn px-2 py-0.5 font-medium ${direction.style}`}>{direction.label}</span>
            {event.event_type && <span className="text-secondary">{event.event_type}</span>}
          </div>
          <time dateTime={dt} className="text-[11px] tabular-nums text-muted">{stamp}</time>
        </div>
        <h2 className="mt-2 break-words text-sm font-semibold leading-relaxed text-foreground">{event.title}</h2>
        <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted">
          {event.sources.map(source => source.url ? (
            <a key={source.source} href={source.url} target="_blank" rel="noreferrer"
              className="inline-flex items-center gap-0.5 text-accent hover:underline">
              {SOURCES[source.source]} <ArrowUpRight className="size-3" aria-hidden="true" />
            </a>
          ) : <span key={source.source}>{SOURCES[source.source]}</span>)}
        </div>
      </header>
      <div className="mt-3 grow border-t border-border pt-3">
        <div className="text-[11px] font-medium text-muted">可能受影响的股票</div>
        {event.stocks.length ? (
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {event.stocks.map(stock => (
              <button type="button" key={stock.symbol} onClick={() => openStock(stock)}
                className="inline-flex min-h-8 flex-wrap items-center gap-x-1.5 rounded-btn border border-border bg-base px-2 py-1 text-xs hover:border-accent hover:text-accent focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent">
                <LineChart className="size-3.5 shrink-0" aria-hidden="true" />
                {stock.name && <span className="font-medium">{stock.name}</span>}
                <span className="font-mono text-[11px] text-muted">{stock.symbol}</span>
              </button>
            ))}
          </div>
        ) : <p className="mt-1.5 text-xs text-muted">来源未标注关联股票</p>}
      </div>
      {event.event_type && (
        <footer className="mt-3 rounded-btn bg-elevated px-2.5 py-2 text-[11px]">
          <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-muted">
            <span>同类公告次日历史频率</span>
            <span className="tabular-nums">样本 {event.sample_size ?? 0}</span>
          </div>
          {event.rates ? (
            <div className="mt-1 flex flex-wrap gap-x-4 tabular-nums">
              <span className="text-bull">涨 {freq(event.rates.up)}</span>
              <span className="text-bear">跌 {freq(event.rates.down)}</span>
              <span className="text-secondary">平 {freq(event.rates.flat)}</span>
            </div>
          ) : <p className="mt-1 text-muted">样本不足</p>}
        </footer>
      )}
    </article>
  )
}

export function MarketEvents() {
  const qc = useQueryClient()
  const [kind, setKind] = useState('')
  const [direction, setDirection] = useState('')
  const [source, setSource] = useState('')
  const [previewStock, setPreviewStock] = useState<MarketEventStock | null>(null)
  const [draft, setDraft] = useState('')
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)
  const [adding, setAdding] = useState(false)
  const [form, setForm] = useState(FORM)
  const list = useQuery({
    queryKey: ['market-events', kind, direction, source, search, page],
    queryFn: () => api.marketEvents(kind, direction, search, page, source),
    staleTime: 15_000,
    refetchInterval: 60_000,
    placeholderData: previous => previous,
  })
  const refresh = () => qc.invalidateQueries({ queryKey: ['market-events'] })
  const sync = useMutation({ mutationFn: api.syncMarketEvents, onSuccess: refresh })
  const add = useMutation({
    mutationFn: api.addMarketEvent,
    onSuccess: () => {
      setAdding(false)
      setForm(FORM)
      setKind('manual')
      setDirection('')
      setSource('')
      setPage(1)
      setSearch('')
      setDraft('')
      void refresh()
    },
  })
  const totalPages = Math.max(1, Math.ceil((list.data?.total ?? 0) / 30))

  function save(event: FormEvent) {
    event.preventDefault()
    add.mutate({ ...form, title: form.title.trim(), symbol: form.symbol.trim(), url: form.url.trim() || undefined })
  }

  return (
    <div className="min-h-full bg-base pb-5">
      <PageHeader title="事件与消息" subtitle="沪深京公司公告与财经快讯" className="max-md:pl-16"
        right={<div className="flex flex-wrap gap-2">
          <button type="button" className={BUTTON} onClick={() => setAdding(!adding)} aria-expanded={adding}>
            <Plus className="size-3.5" /> 记录事件
          </button>
          <button type="button" className={BUTTON} disabled={sync.isPending} onClick={() => sync.mutate(false)}>
            <RefreshCw className={`size-3.5 ${sync.isPending ? 'animate-spin' : ''}`} /> 同步最新
          </button>
        </div>}
      />
      <div className="mx-auto max-w-[95rem] space-y-3 px-3 pt-3 md:px-5">
        {adding && (
          <form onSubmit={save} className="flex flex-wrap items-end gap-2 rounded-card border border-border bg-surface p-3">
            <label className="flex w-full flex-col gap-1 text-xs text-muted sm:flex-1">
              事件标题
              <input className={CONTROL} required maxLength={200} value={form.title}
                onChange={event => setForm({ ...form, title: event.target.value })} />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              股票代码（可选）
              <input className={CONTROL} placeholder="600519.SH" value={form.symbol} maxLength={9}
                onChange={event => setForm({ ...form, symbol: event.target.value.toUpperCase() })} />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              影响方向
              <select className={CONTROL} value={form.direction}
                onChange={event => setForm({ ...form, direction: event.target.value as MarketEventDirection })}>
                {Object.entries(DIRECTIONS).map(([key, item]) => <option key={key} value={key}>{item.label}</option>)}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              原文链接（可选）
              <input type="url" className={CONTROL} value={form.url} onChange={event => setForm({ ...form, url: event.target.value })} />
            </label>
            <button className={BUTTON} disabled={add.isPending || !form.title.trim()}>保存记录</button>
          </form>
        )}

        <section aria-label="查找事件" className="rounded-card border border-border bg-surface p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <form className="flex flex-wrap gap-2" onSubmit={event => { event.preventDefault(); setSearch(draft.trim()); setPage(1) }}>
              <input type="search" aria-label="搜索消息或股票" placeholder="标题、股票代码或名称" className={CONTROL}
                value={draft} maxLength={100} onChange={event => setDraft(event.target.value)} />
              <button className={BUTTON} type="submit"><Search className="size-3.5" /> 搜索</button>
              <select aria-label="消息类型" className={CONTROL} value={kind}
                onChange={event => { setKind(event.target.value); setPage(1) }}>
                <option value="">全部消息</option><option value="notice">公司公告</option>
                <option value="news">财经快讯</option><option value="manual">手动记录</option>
              </select>
              <select aria-label="影响方向" className={CONTROL} value={direction}
                onChange={event => { setDirection(event.target.value); setPage(1) }}>
                <option value="">全部方向</option>
                {Object.entries(DIRECTIONS).map(([key, item]) => <option key={key} value={key}>{item.label}</option>)}
              </select>
              <select aria-label="资讯来源" className={CONTROL} value={source}
                onChange={event => { setSource(event.target.value); setPage(1) }}>
                <option value="">全部来源</option>
                {Object.entries(SOURCES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
            </form>
            <button type="button" className={BUTTON} onClick={() => sync.mutate(true)} disabled={sync.isPending}>
              补近30天重点公告
            </button>
          </div>
          <div className="mt-2 flex flex-wrap items-start justify-between gap-2 text-[11px] text-muted">
            <details>
              <summary className="cursor-pointer">影响方向与概率口径</summary>
              <p className="mt-1 max-w-4xl">
                公告方向按标题中的事件类型归类，方向尚不明确的快讯列为中性。
                概率取过去60天已收录的同类公告，统计公告发布后的首个交易日从开盘到收盘的涨、跌、平频率。
                使用该条消息发布日前已完成的样本，同一股票同一天的同类公告只计一次，少于 {list.data?.min_samples ?? 30} 个样本时留空。
              </p>
            </details>
            <span>每两小时自动同步 · 上次同步 {list.data?.last_sync?.slice(0, 19).replace('T', ' ') ?? '尚未同步'}</span>
          </div>
          {sync.data && <p role="status" className="mt-2 text-xs text-secondary">
            本轮读取 {sync.data.counts.notice} 条公告关联、{sync.data.counts.news} 条快讯
            {Object.entries(sync.data.sources).map(([key, count]) => ` · ${SOURCES[key as MarketEventSource]} ${count}`).join('')}
            {sync.data.limited ? ' · 公告达到本轮分页上限' : ''}
            {sync.data.failed.length ? ` · 读取失败：${sync.data.failed.join('、')}` : ''}
          </p>}
        </section>

        <section aria-label="事件列表">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 2xl:grid-cols-3">
            {list.data?.rows.map(row => <EventCard key={row.id} event={row} openStock={setPreviewStock} />)}
          </div>
          {(list.isLoading || list.isError || list.data?.total === 0) && (
            <p className="p-6 text-center text-sm text-muted">
              {list.isLoading ? '正在读取事件…' : list.isError ? '事件列表加载失败' : '没有匹配的消息'}
            </p>
          )}
          <div className="mt-3 flex items-center justify-between rounded-card border border-border bg-surface p-2 text-xs text-muted">
            <span className="px-1">共 {(list.data?.total ?? 0).toLocaleString()} 条</span>
            <div className="flex items-center gap-2">
              <button className={BUTTON} aria-label="上一页" disabled={page <= 1 || list.isFetching}
                onClick={() => setPage(page - 1)}><ChevronLeft className="size-4" /></button>
              <span>{page} / {totalPages}</span>
              <button className={BUTTON} aria-label="下一页" disabled={page >= totalPages || list.isFetching}
                onClick={() => setPage(page + 1)}><ChevronRight className="size-4" /></button>
            </div>
          </div>
        </section>
      </div>
      <StockPreviewDialog symbol={previewStock?.symbol ?? null} name={previewStock?.name} onClose={() => setPreviewStock(null)} />
    </div>
  )
}
