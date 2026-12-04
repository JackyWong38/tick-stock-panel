import { useMutation, useQuery } from '@tanstack/react-query'
import { BookOpen, ExternalLink, Sparkles } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { PageHeader } from '@/components/PageHeader'
import { MarkdownRenderer } from '@/components/financials/MarkdownRenderer'
import { StockFinancialSearch } from '@/components/financials/StockFinancialSearch'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import type { Evidence, Framework, Perspective, ViewStatus } from './types'
import { FutuResearchPanel } from './FutuResearchPanel'

const section = 'rounded-card border border-border bg-surface p-4'
const secondary = 'inline-flex items-center justify-center gap-1.5 rounded-btn border border-border px-2.5 py-1.5 text-xs text-secondary hover:text-foreground'
const statusLabels: Record<ViewStatus, string> = { positive: '条件较吻合', negative: '存在反向证据', mixed: '信号分化', insufficient: '证据不足' }
const statusColors: Record<ViewStatus, string> = { positive: 'text-emerald-400', negative: 'text-warning', mixed: 'text-accent', insufficient: 'text-muted' }
const supportedCode = /^\d{6}\.(SH|SZ|BJ)$/

function formatValue(item: Evidence) {
  if (item.value == null) return '—'
  const value = typeof item.value === 'number' ? item.value.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) : item.value
  return item.unit ? `${value}${item.unit === '%' ? '' : ' '}${item.unit}` : value
}

function BookSource({ framework }: { framework: Framework }) {
  return <a href={framework.source_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs text-muted hover:text-accent">
    《{framework.book}》<ExternalLink aria-hidden className="h-3 w-3" />
  </a>
}

function PerspectiveCard({ view, framework, assetType }: { view: Perspective; framework?: Framework; assetType: 'stock' | 'etf' }) {
  const statusLabel = view.id === 'fund' && view.evidence.length > 0
    ? '披露资料'
    : assetType === 'etf' && view.id !== 'fund' && view.status === 'insufficient' && view.missing.length === 0
      ? '不适用'
      : statusLabels[view.status]
  return (
    <article className={section}>
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div><h2 className="font-semibold text-foreground">{view.title}</h2>{framework && <BookSource framework={framework} />}</div>
        <span className={`rounded-btn bg-elevated px-2 py-1 text-xs ${statusColors[view.status]}`}>{statusLabel}</span>
      </header>
      <p className="mt-2 text-sm leading-relaxed text-secondary">{view.summary}</p>
      {view.evidence.length > 0 && <ul className="mt-3 divide-y divide-border border-y border-border">
        {view.evidence.map(item => <li key={item.id} className="py-2 text-xs">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
            <span className="font-medium text-foreground">{item.label}</span>
            <span className="flex gap-2 font-mono"><span className="text-secondary">{formatValue(item)}</span><span className={statusColors[item.status]}>{item.status === 'insufficient' ? '参考数据' : statusLabels[item.status]}</span></span>
          </div>
          <p className="mt-1 leading-relaxed text-secondary">{item.detail}</p>
          <p className="mt-0.5 text-[10px] leading-relaxed text-muted">{[item.basis, item.as_of].filter(Boolean).join(' · ')}</p>
        </li>)}
      </ul>}
      {view.missing.length > 0 && <div className="mt-3 rounded-btn bg-elevated p-2.5 text-xs leading-relaxed text-muted">
        <span className="font-medium text-secondary">还需核对</span>
        <ul className="mt-1 list-disc space-y-0.5 pl-4">{view.missing.map(item => <li key={item}>{item}</li>)}</ul>
      </div>}
    </article>
  )
}

function SymbolReview({ symbol, frameworks }: { symbol: string; frameworks: Framework[] }) {
  const evaluation = useQuery({
    queryKey: QK.investmentEvaluation(symbol), queryFn: ({ signal }) => api.investmentEvaluation(symbol, signal),
    staleTime: 60_000, retry: false, refetchOnWindowFocus: false,
  })
  const supplement = useQuery({
    queryKey: QK.investmentSupplement(symbol), queryFn: () => api.supplementInvestmentEvidence(symbol),
    staleTime: 180_000, enabled: evaluation.data?.symbol === symbol && evaluation.data.supplement_available === true,
    retry: false, retryOnMount: false, refetchOnWindowFocus: false,
  })
  const supplementResult = supplement.data?.symbol === symbol ? supplement.data : undefined
  const commentary = useMutation({ mutationFn: () => supplement.isFetching || supplementResult
    ? api.investmentCommentary(symbol, true)
    : api.investmentCommentary(symbol) })

  if (evaluation.isPending) return <p className={`${section} text-sm text-muted`} role="status">正在读取公开行情和已披露财务…</p>
  if (evaluation.isError) return <div className={`${section} flex flex-wrap items-center gap-3 text-sm text-danger`} role="alert">
    {evaluation.error.message}<button type="button" className={secondary} onClick={() => void evaluation.refetch()}>重试</button>
  </div>
  const result = supplementResult ?? evaluation.data
  const frameworksById = new Map(frameworks.map(framework => [framework.id, framework]))

  return <>
    <section className={section}>
      <h2 className="flex flex-wrap items-baseline gap-2 text-lg font-semibold text-foreground">
        {result.name || result.symbol}{result.name && <span className="font-mono text-xs text-muted">{result.symbol}</span>}
        <span className="rounded-btn bg-elevated px-2 py-0.5 text-xs font-normal text-secondary">{result.asset_type === 'etf' ? 'ETF' : 'A 股'}</span>
      </h2>
      <dl className="mt-3 grid gap-2 text-xs sm:grid-cols-3">
        <div><dt className="text-muted">行情截至</dt><dd className="mt-0.5 text-secondary">{result.as_of ?? '无本地行情'}</dd></div>
        <div><dt className="text-muted">价格口径</dt><dd className="mt-0.5 text-secondary">{result.price_basis ?? '—'}</dd></div>
        {result.asset_type === 'etf'
          ? <div><dt className="text-muted">公司财务字段</dt><dd className="mt-0.5 text-secondary">不适用（ETF 是基金产品，没有单一公司的财务口径）</dd></div>
          : <div><dt className="text-muted">最近财务披露</dt><dd className="mt-0.5 text-secondary">{[result.financial_as_of ?? '暂无财务披露数据', result.financial_source].filter(Boolean).join(' · ')}</dd></div>}
      </dl>
      <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-muted">
        <button type="button" className={`${secondary} disabled:opacity-50`} disabled={supplement.isFetching || commentary.isPending}
          onClick={() => void supplement.refetch()}>
          {supplement.isFetching ? '正在补查…' : supplement.isError ? '重试补查' : supplementResult ? '刷新补查' : '补查公开资料'}
        </button>
        {supplement.isSuccess && supplementResult?.supplement_added === true && <span role="status">已补充新的公开证据。</span>}
        {supplement.isSuccess && supplementResult?.supplement_added === false && <span role="status">数据源暂无可用补充。</span>}
        {supplement.isError && <span role="alert" className="text-danger">补查失败。{supplement.error.message}</span>}
      </div>
      <p className="mt-3 text-xs leading-relaxed text-muted">{result.disclaimer}</p>
    </section>

    <div className="grid items-start gap-3 lg:grid-cols-2">
      {result.frameworks.map(view => <PerspectiveCard key={view.id} view={view} framework={frameworksById.get(view.id)} assetType={result.asset_type} />)}
    </div>

    <section className={section} aria-labelledby="investment-ai">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div><h2 id="investment-ai" className="font-semibold text-foreground">AI 综合点评</h2>
          <p className="mt-1 text-xs leading-relaxed text-muted">点击后，当前 AI 配置会收到证券代码和本页的公开证据摘要。</p></div>
        <button type="button" onClick={() => commentary.mutate()} disabled={commentary.isPending}
          className="inline-flex items-center gap-1.5 rounded-btn bg-accent px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50">
          <Sparkles aria-hidden className="h-3.5 w-3.5" />{commentary.isPending ? '生成中…' : commentary.data ? '重新生成点评' : '生成 AI 点评'}
        </button>
      </div>
      {commentary.isError && <div className="mt-3 text-xs text-danger" role="alert">{commentary.error.message}</div>}
      {commentary.data?.symbol === symbol && <div className="mt-3 border-t border-border pt-3">
        <p className="mb-2 text-[11px] text-muted">行情截至 {commentary.data.as_of ?? '无本地行情'}</p>
        <MarkdownRenderer content={commentary.data.commentary} />
      </div>}
    </section>
  </>
}

export function InvestmentReviewPage() {
  const [params, setParams] = useSearchParams()
  const rawSymbol = params.get('symbol')?.trim().toUpperCase() ?? ''
  const symbol = supportedCode.test(rawSymbol) ? rawSymbol : ''
  const frameworks = useQuery({ queryKey: QK.investmentFrameworks, queryFn: api.investmentFrameworks, staleTime: Infinity, retry: false })

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-base">
      <PageHeader title="投资经典点评" subtitle="同一证券，从价值、成长、趋势和风险四个角度核对" right={<Link to="/real-holdings" className={secondary}>真实持仓</Link>} />
      <main className="min-h-0 flex-1 overflow-y-auto p-4 md:p-5">
        <div className="mx-auto max-w-6xl space-y-3">
          <section className={section}>
            <label htmlFor="investment-instrument" className="mb-2 block text-xs text-secondary">搜索 A 股或场内 ETF</label>
            <StockFinancialSearch inputId="investment-instrument" assetTypes="stock,etf" className="mx-0" onSelect={code => setParams({ symbol: code })} />
            {rawSymbol && !symbol && <p className="mt-2 text-xs text-danger" role="alert">请选择沪、深或北交所的 A 股或场内 ETF。</p>}
          </section>
          {frameworks.isError && <p className="text-xs text-warning" role="alert">参考书目加载失败。<button type="button" className="ml-2 text-accent" onClick={() => void frameworks.refetch()}>重试</button></p>}
          <FutuResearchPanel key={`futu:${symbol}`} symbol={symbol || undefined} />
          {symbol ? <SymbolReview key={symbol} symbol={symbol} frameworks={frameworks.data?.frameworks ?? []} /> : (
            <section className={section}>
              <h2 className="mb-3 flex items-center gap-1.5 font-semibold text-foreground"><BookOpen aria-hidden className="h-4 w-4 text-accent" />参考书目与核对方向</h2>
              {frameworks.isPending && <p role="status" className="text-xs text-muted">参考书目加载中…</p>}
              <ul className="grid gap-3 md:grid-cols-2">
                {frameworks.data?.frameworks.map(framework => <li key={framework.id} className="rounded-btn bg-elevated p-3">
                  <h3 className="text-sm font-medium text-foreground">{framework.title}</h3><BookSource framework={framework} />
                  <p className="mt-1 text-xs leading-relaxed text-secondary">{framework.focus}</p>
                </li>)}
              </ul>
            </section>
          )}
        </div>
      </main>
    </div>
  )
}
