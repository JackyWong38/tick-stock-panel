import { useQuery } from '@tanstack/react-query'
import { ArrowUpRight, Clock3, RefreshCw, TrendingUp } from 'lucide-react'
import { Link } from 'react-router-dom'
import {
  formatForecastProbability,
  getLiveForecast,
  getPreviousForecastReview,
  limitForecastKeys,
  type ForecastOutcome,
  type ForecastReview,
  type ForecastReviewRow,
  type ForecastState,
} from './client'

const outcomeMeta: Record<ForecastOutcome, { label: string; tone: string }> = {
  hit: { label: '命中', tone: 'text-bull' },
  missed: { label: '漏报涨停', tone: 'text-warning' },
  false_positive: { label: '预测未涨停', tone: 'text-bear' },
  pending: { label: '待核验', tone: 'text-warning' },
}

function dateLabel(value: string | null | undefined): string {
  return value?.replace('T', ' ') || '—'
}

function forecastStateLabel(state: ForecastState): string {
  if (state === 'ready') return '预测就绪'
  if (state === 'stale') return '使用带日期的旧快照'
  return '模型预热中'
}

function ReviewExamples({ rows }: { rows: ForecastReviewRow[] }) {
  const groups = (['hit', 'missed', 'false_positive'] as const)
    .map(outcome => ({ outcome, rows: rows.filter(row => row.outcome === outcome).slice(0, 2) }))
    .filter(group => group.rows.length)

  if (!groups.length) return null

  return (
    <div className="mt-2 grid gap-2 sm:grid-cols-3">
      {groups.map(({ outcome, rows: examples }) => (
        <div key={outcome} className="min-w-0 rounded-btn border border-border/70 bg-base/70 px-2 py-1.5">
          <div className={`text-[10px] font-semibold ${outcomeMeta[outcome].tone}`}>{outcomeMeta[outcome].label}实例</div>
          <ul className="mt-1 space-y-1">
            {examples.map((row, index) => (
              <li key={`${row.symbol}-${index}`} className="flex min-w-0 items-center justify-between gap-2 text-[10px]">
                <span className="min-w-0 truncate text-secondary" title={`${row.name} ${row.symbol}`}>{row.name || row.symbol}</span>
                <span className="shrink-0 font-mono tabular-nums text-foreground">
                  {formatForecastProbability(row.probability) ?? '—'}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  )
}

function Count({ label, value, tone }: { label: string; value: number; tone: string }) {
  return (
    <div className="min-w-0 rounded-btn bg-base/80 px-2 py-1.5">
      <div className="truncate text-[10px] text-muted">{label}</div>
      <div className={`mt-0.5 font-mono text-sm font-semibold tabular-nums ${tone}`}>{value.toLocaleString()}</div>
    </div>
  )
}

function ReviewDetails({ rows }: { rows: ForecastReviewRow[] }) {
  if (!rows.length) return null
  return <details className="mt-2 rounded-btn border border-border/70 bg-base/70 px-2 text-[10px]">
    <summary className="cursor-pointer py-1.5 font-medium text-accent">展开全部复盘记录（{rows.length} 只）</summary>
    <ul className="max-h-48 divide-y divide-border/60 overflow-y-auto">
      {rows.map(row => <li key={row.symbol} className="grid grid-cols-[minmax(0,1fr)_4rem_5rem] items-center gap-1.5 py-1.5">
        <span className="truncate text-foreground" title={`${row.name} ${row.symbol}`}>{row.name} <span className="text-muted">{row.symbol}</span></span>
        <span className="text-right font-mono tabular-nums">{formatForecastProbability(row.probability) ?? '—'}</span>
        <span className={`text-right ${outcomeMeta[row.outcome].tone}`}>{outcomeMeta[row.outcome].label}</span>
      </li>)}
    </ul>
  </details>
}

function getReviewCounts(review?: ForecastReview) {
  const rows = review?.rows ?? []
  const derived = {
    hit: rows.filter(row => row.outcome === 'hit').length,
    missed: rows.filter(row => row.outcome === 'missed').length,
    false_positive: rows.filter(row => row.outcome === 'false_positive').length,
    pending: rows.filter(row => row.outcome === 'pending').length,
  }
  return {
    hit: review?.counts?.hit ?? derived.hit,
    missed: review?.counts?.missed ?? derived.missed,
    false_positive: review?.counts?.false_positive ?? derived.false_positive,
    pending: review?.counts?.pending ?? derived.pending,
  }
}

function ReviewPanel({ review, isLoading, isError }: {
  review?: ForecastReview
  isLoading: boolean
  isError: boolean
}) {
  const state = review?.state ?? (review?.rows.length ? 'settled' : 'unavailable')
  const counts = getReviewCounts(review)
  const latestAvailableDate = review?.dates?.[0]

  return (
    <section aria-label="最近交易日预测复盘" className="min-w-0 rounded-md border border-border/70 bg-surface/60 p-2.5">
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <div className="flex min-w-0 items-center gap-1.5">
          <Clock3 className="h-3.5 w-3.5 shrink-0 text-accent" />
          <h3 className="text-xs font-semibold text-foreground">最近交易日复盘</h3>
        </div>
        {review?.state && (
          <span className={`rounded-full px-1.5 py-0.5 text-[9px] font-medium ${state === 'settled' ? 'bg-bull/10 text-bull' : state === 'pending' ? 'bg-warning/10 text-warning' : 'bg-elevated text-muted'}`}>
            {state === 'settled' ? '已核验' : state === 'pending' ? '等待收盘核验' : '暂不可用'}
          </span>
        )}
      </div>

      <p className="mt-1 text-[10px] leading-4 text-secondary">
        {review?.date
          ? <>核验日 <span className="font-mono text-foreground">{dateLabel(review.date)}</span>{review.feature_date && <> · 特征日 <span className="font-mono text-foreground">{dateLabel(review.feature_date)}</span></>}{review.threshold != null && <> · 当时的门槛 &gt;{formatForecastProbability(review.threshold)}</>}</>
          : '按最近交易日查找对应预测快照，不回退到更早日期。'}
      </p>

      {isLoading ? (
        <div className="mt-3 py-3 text-center text-[11px] text-muted">正在读取最近交易日复盘…</div>
      ) : isError ? (
        <div role="status" className="mt-2 rounded-btn border border-danger/20 bg-danger/5 px-2 py-2 text-[11px] text-danger">
          复盘服务暂时不可用，可前往完整页面重试。
        </div>
      ) : state === 'settled' ? (
        <>
          <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
            <Count label="预测命中" value={counts.hit} tone="text-bull" />
            <Count label="漏掉涨停" value={counts.missed} tone="text-warning" />
            <Count label="预测未涨停" value={counts.false_positive} tone="text-bear" />
            <Count label="待核验" value={counts.pending} tone="text-muted" />
          </div>
          <ReviewExamples rows={review?.rows ?? []} />
          {!review?.rows.length && <p className="mt-2 text-[10px] text-muted">本次复盘没有可展示的个股实例。</p>}
        </>
      ) : state === 'pending' ? (
        <div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
          <Count label="已命中" value={counts.hit} tone="text-bull" />
          <Count label="漏掉涨停" value={counts.missed} tone="text-warning" />
          <Count label="预测未涨停" value={counts.false_positive} tone="text-bear" />
          <Count label="待核验" value={counts.pending} tone="text-muted" />
          <p className="col-span-full text-[10px] leading-4 text-secondary">该交易日仍在等待收盘行情，结果可能继续变化。</p>
          {!!review?.rows.some(row => row.outcome === 'pending') && (
            <div className="col-span-full rounded-btn border border-border/70 bg-base/70 px-2 py-1.5">
              <div className="text-[10px] font-semibold text-secondary">待核验候选</div>
              <ul className="mt-1 grid gap-x-3 gap-y-1 sm:grid-cols-2">
                {review.rows.filter(row => row.outcome === 'pending').slice(0, 4).map((row, index) => (
                  <li key={`${row.symbol}-${index}`} className="flex min-w-0 items-center justify-between gap-2 text-[10px]">
                    <span className="min-w-0 truncate text-secondary" title={`${row.name} ${row.symbol}`}>{row.name || row.symbol}</span>
                    <span className="shrink-0 font-mono tabular-nums text-foreground">{formatForecastProbability(row.probability) ?? '—'}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      ) : (
        <div className="mt-2 rounded-btn border border-dashed border-border px-2 py-2 text-[10px] leading-4 text-secondary">
          最近交易日的预测快照暂不可用，首页不会用更早的结果代替。
          {latestAvailableDate && <span className="ml-1">最近可用复盘：<span className="font-mono text-foreground">{latestAvailableDate}</span></span>}
        </div>
      )}
      {(state === 'settled' || state === 'pending') && <ReviewDetails rows={review?.rows ?? []} />}
    </section>
  )
}

export function DashboardForecast() {
  const live = useQuery({
    queryKey: limitForecastKeys.live(),
    queryFn: () => getLiveForecast(),
    staleTime: 10_000,
    refetchInterval: 20_000,
    refetchIntervalInBackground: false,
  })
  const review = useQuery({
    queryKey: limitForecastKeys.previousReview(),
    queryFn: getPreviousForecastReview,
    staleTime: 60_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
  })
  const snapshot = live.data
  const threshold = snapshot?.threshold ?? 0.2

  return (
    <section aria-label="涨停预测与复盘" className="mb-1.5 rounded-card border border-border bg-surface/80 p-2.5 shadow-[0_1px_3px_hsl(var(--border)/0.2)] sm:p-3">
      <header className="mb-2 flex flex-wrap items-center justify-between gap-2 border-b border-border/70 pb-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-accent/10 text-accent"><TrendingUp className="h-4 w-4" /></span>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-foreground">涨停概率与预测复盘</h2>
            <p className="text-[10px] text-secondary">预测下一交易日收盘涨停 · 严格超过 {formatForecastProbability(threshold)}</p>
          </div>
        </div>
        <Link to="/limit-forecast" className="inline-flex min-h-7 shrink-0 items-center gap-1 rounded-btn px-2 text-[11px] text-accent transition-colors hover:bg-accent/10">
          全部预测与复盘 <ArrowUpRight className="h-3.5 w-3.5" />
        </Link>
      </header>

      <div className="grid min-w-0 gap-2.5 xl:grid-cols-[1.05fr_1fr]">
        <section aria-label="下一交易日涨停概率" className="min-w-0 rounded-md border border-border/70 bg-surface/60 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <h3 className="text-xs font-semibold text-foreground">下一交易日收盘涨停概率</h3>
            {snapshot?.state && (
              <span className={`rounded-full px-1.5 py-0.5 text-[9px] font-medium ${snapshot.state === 'ready' ? 'bg-bull/10 text-bull' : 'bg-warning/10 text-warning'}`}>
                {forecastStateLabel(snapshot.state)}
              </span>
            )}
          </div>
          <p className="mt-1 text-[10px] leading-4 text-secondary">
            特征日 <span className="font-mono text-foreground">{dateLabel(snapshot?.feature_date)}</span>
            {' · '}目标日 <span className="font-mono text-foreground">{dateLabel(snapshot?.target_date)}</span>
            {' · '}更新 <span className="font-mono text-foreground">{dateLabel(snapshot?.as_of)}</span>
          </p>

          {live.isLoading && !snapshot ? (
            <div className="mt-3 py-4 text-center text-[11px] text-muted">正在读取盘中预测…</div>
          ) : live.isError && !snapshot ? (
            <div role="status" className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-btn border border-danger/20 bg-danger/5 px-2 py-2 text-[11px] text-danger">
              <span>预测服务暂时不可用，请检查数据源或登录状态。</span>
              <button type="button" onClick={() => void live.refetch()} disabled={live.isFetching} className="inline-flex items-center gap-1 rounded px-1.5 py-1 hover:bg-danger/10 disabled:opacity-50">
                <RefreshCw className={`h-3 w-3 ${live.isFetching ? 'animate-spin' : ''}`} />重试
              </button>
            </div>
          ) : !snapshot ? (
            <div className="mt-2 rounded-btn border border-dashed border-border px-2 py-2 text-[11px] text-secondary">暂无预测数据，请确认预测服务和行情数据源已就绪。</div>
          ) : snapshot.rows.length ? (
            <ol className="mt-2 grid gap-1 sm:grid-cols-2">
              {snapshot.rows.slice(0, 6).map((row, index) => (
                <li key={row.symbol} className="grid min-w-0 grid-cols-[18px_minmax(0,1fr)_auto] items-center gap-1.5 rounded-btn border border-border/60 bg-base/70 px-2 py-1.5">
                  <span className="text-center font-mono text-[9px] text-muted">{index + 1}</span>
                  <span className="min-w-0">
                    <span className="block truncate text-[11px] font-medium text-foreground" title={row.name}>{row.name || row.symbol}</span>
                    <span className="block truncate font-mono text-[9px] text-muted">{row.symbol} · {row.samples.toLocaleString()} 样本</span>
                  </span>
                  <strong className="font-mono text-xs tabular-nums text-accent">{formatForecastProbability(row.probability) ?? '—'}</strong>
                </li>
              ))}
            </ol>
          ) : (
            <div className="mt-2 rounded-btn border border-dashed border-border px-2 py-2 text-[11px] text-secondary">
              {snapshot.state === 'warming' ? '模型预热中，暂时没有可展示的候选。' : `当前没有概率严格超过 ${formatForecastProbability(threshold)} 的股票。`}
            </div>
          )}
        </section>

        <ReviewPanel review={review.data} isLoading={review.isLoading} isError={review.isError} />
      </div>
    </section>
  )
}
