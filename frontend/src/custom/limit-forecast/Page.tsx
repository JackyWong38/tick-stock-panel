import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertCircle, RefreshCw } from 'lucide-react'
import { ErrorState } from '@/components/ErrorState'
import { EmptyState } from '@/components/EmptyState'
import { getForecastReview, getLiveForecast, limitForecastKeys, formatForecastProbability, type ForecastOutcome, type ForecastState } from './client'

const stateCopy: Record<ForecastState, string> = {
  ready: '预测就绪',
  warming: '模型预热中',
  stale: '快照已过期',
}

const outcomeCopy: Record<ForecastOutcome, string> = {
  hit: '预测成功',
  missed: '漏掉涨停',
  false_positive: '预测后未涨停',
}

function percent(value: number): string {
  return `${(value * 100).toFixed(1)}%`
}

function DisplayDate({ value }: { value: string | null }) {
  return <>{value || '—'}</>
}

export function LimitForecast() {
  const [selectedDate, setSelectedDate] = useState('')
  const live = useQuery({
    queryKey: limitForecastKeys.live(),
    queryFn: () => getLiveForecast(),
    refetchInterval: 20_000,
    refetchIntervalInBackground: false,
    staleTime: 10_000,
  })
  const review = useQuery({
    queryKey: limitForecastKeys.review(selectedDate || undefined),
    queryFn: () => getForecastReview(selectedDate || undefined),
    staleTime: 60_000,
    refetchInterval: 60_000,
  })

  if (live.isError) {
    return <div className="mx-auto max-w-4xl p-6"><ErrorState hint={live.error instanceof Error ? live.error.message : '预测接口暂时不可用'} onRetry={() => void live.refetch()} /></div>
  }

  const snapshot = live.data
  const results = review.data
  const coverage = snapshot && snapshot.universe > 0 ? snapshot.covered / snapshot.universe : 0
  const hits = results?.rows.filter(row => row.outcome === 'hit').length ?? 0
  const missed = results?.rows.filter(row => row.outcome === 'missed').length ?? 0
  const falsePositives = results?.rows.filter(row => row.outcome === 'false_positive').length ?? 0

  return (
    <main className="mx-auto flex h-full w-full max-w-[100rem] flex-col gap-5 overflow-auto p-4 sm:p-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-foreground">下一交易日涨停概率</h1>
          <p className="mt-1 text-sm text-secondary">概率用于候选排序，结果以次日真实行情核验。</p>
        </div>
        <button
          type="button"
          className="inline-flex h-9 items-center gap-2 rounded-btn border border-border px-3 text-sm text-secondary hover:bg-elevated disabled:opacity-50"
          onClick={() => { void live.refetch(); void review.refetch() }}
          disabled={live.isFetching || review.isFetching}
        >
          <RefreshCw className={`h-4 w-4 ${live.isFetching ? 'animate-spin' : ''}`} />刷新
        </button>
      </header>

      <section className="rounded-card border border-border bg-surface p-4 sm:p-5" aria-label="当前预测快照">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-semibold text-foreground">盘中候选</h2>
          {snapshot && <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${snapshot.state === 'ready' ? 'bg-emerald-500/10 text-emerald-600' : 'bg-amber-500/10 text-amber-600'}`}>{stateCopy[snapshot.state]}</span>}
        </div>
        <p className="mt-1 text-xs leading-5 text-secondary">
          快照基于当前可用盘中数据。目标为 <DisplayDate value={snapshot?.target_date ?? null} /> 下一交易日收盘涨停。
          特征日期 <DisplayDate value={snapshot?.feature_date ?? null} />，更新时间 <DisplayDate value={snapshot?.as_of ?? null} />。
        </p>
        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Metric label="全市场覆盖" value={snapshot ? `${snapshot.covered.toLocaleString()} / ${snapshot.universe.toLocaleString()}` : '—'} />
          <Metric label="覆盖率" value={snapshot ? percent(coverage) : '—'} />
          <Metric label="严格超过 40%" value={snapshot ? snapshot.rows.length.toLocaleString() : '—'} />
          <Metric label="模型版本" value={snapshot?.model_version ?? '—'} />
        </div>
        {live.isLoading ? <div className="py-10 text-center text-sm text-secondary">正在读取盘中预测…</div> : !snapshot?.rows.length ? (
          <div className="mt-4"><EmptyState title="暂无超过 40% 的候选" hint="模型预热完成后，符合阈值的股票会出现在这里。" /></div>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[34rem] text-left text-sm">
              <thead className="border-b border-border text-xs text-secondary"><tr><th className="px-2 py-2">排名</th><th className="px-2 py-2">股票</th><th className="px-2 py-2">下一交易日收盘涨停概率</th><th className="px-2 py-2">样本数</th></tr></thead>
              <tbody>{snapshot.rows.map((row, index) => <tr key={row.symbol} className="border-b border-border/60 last:border-0">
                <td className="px-2 py-2.5 tabular-nums text-secondary">{index + 1}</td>
                <td className="px-2 py-2.5 font-medium text-foreground">{row.name}<span className="ml-2 font-mono text-xs text-secondary">{row.symbol}</span></td>
                <td className="px-2 py-2.5 font-semibold tabular-nums text-accent">{formatForecastProbability(row.probability)}</td>
                <td className="px-2 py-2.5 tabular-nums text-secondary">{row.samples.toLocaleString()}</td>
              </tr>)}</tbody>
            </table>
          </div>
        )}
      </section>

      <section className="rounded-card border border-border bg-surface p-4 sm:p-5" aria-label="预测复盘">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div><h2 className="font-semibold text-foreground">预测复盘</h2><p className="mt-1 text-xs text-secondary">使用次日收盘真实行情标注预测结果。</p></div>
          <label className="flex items-center gap-2 text-xs text-secondary">核验日期
            <select className="h-9 rounded-btn border border-border bg-base px-2 text-sm text-foreground" value={selectedDate} onChange={event => setSelectedDate(event.target.value)}>
              <option value="">最近快照</option>
              {(results?.dates ?? []).map(date => <option key={date} value={date}>{date}</option>)}
            </select>
          </label>
        </div>
        {review.isError ? <div className="mt-4 flex items-center gap-2 text-sm text-danger"><AlertCircle className="h-4 w-4" />读取复盘失败</div> : review.isLoading ? <div className="py-8 text-center text-sm text-secondary">正在读取复盘…</div> : !results?.rows.length ? (
          <div className="mt-4"><EmptyState title="暂无已核验快照" hint="次日行情可用后，预测记录会显示成功、漏掉和未涨停结果。" /></div>
        ) : (
          <>
            <p className="mt-3 text-xs text-secondary">核验日 {results.date ?? '—'}，收盘快照日 {results.feature_date ?? '—'}。</p>
            <div className="mt-3 grid grid-cols-2 gap-2 lg:grid-cols-5">
              <Metric label={outcomeCopy.hit} value={hits.toLocaleString()} />
              <Metric label={outcomeCopy.missed} value={missed.toLocaleString()} />
              <Metric label={outcomeCopy.false_positive} value={falsePositives.toLocaleString()} />
              <Metric label="命中率" value={hits + falsePositives ? percent(hits / (hits + falsePositives)) : '—'} />
              <Metric label="实际涨停召回率" value={hits + missed ? percent(hits / (hits + missed)) : '—'} />
            </div>
            <div className="mt-3 max-h-72 overflow-auto rounded-btn border border-border">
              <table className="w-full text-left text-sm"><thead className="sticky top-0 bg-elevated text-xs text-secondary"><tr><th className="px-3 py-2">股票</th><th className="px-3 py-2">概率</th><th className="px-3 py-2">结果</th></tr></thead>
                <tbody>{results.rows.map((row, index) => <tr key={`${row.symbol}-${index}`} className="border-t border-border/60"><td className="px-3 py-2 text-foreground">{row.name}<span className="ml-2 font-mono text-xs text-secondary">{row.symbol}</span></td><td className="px-3 py-2 tabular-nums text-secondary">{formatForecastProbability(row.probability) ?? '—'}</td><td className="px-3 py-2"><OutcomeBadge outcome={row.outcome} /></td></tr>)}</tbody>
              </table>
            </div>
          </>
        )}
        <div className="mt-4 border-t border-border pt-4">
          <h3 className="text-sm font-semibold text-foreground">每周 AI 校准分析</h3>
          {!results?.weekly ? <p className="mt-2 text-sm text-secondary">暂无周度校准记录。</p> : (
            <>
              <div className="mt-2 grid grid-cols-2 gap-3 sm:grid-cols-4">
                <Metric label="校准周" value={results.weekly.week} />
                <Metric label="Brier 分数" value={results.weekly.brier.toFixed(4)} />
                <Metric label="基线 Brier" value={results.weekly.baseline_brier.toFixed(4)} />
                <Metric label="校准样本" value={results.weekly.samples.toLocaleString()} />
              </div>
              <p className="mt-2 text-xs text-secondary">校准版本{results.weekly.adopted ? '已采纳' : '未采纳，继续观察'}。</p>
              {results.weekly.observed && (
                <p className="mt-2 text-xs text-secondary">
                  实盘快照核验 {results.weekly.observed.samples.toLocaleString()} 条，候选 Brier {results.weekly.observed.brier.toFixed(4)}，原版本 {results.weekly.observed.baseline_brier.toFixed(4)}。
                </p>
              )}
              {results.weekly.report && <pre className="mt-3 whitespace-pre-wrap break-words rounded-btn bg-base p-3 text-sm leading-6 text-secondary">{results.weekly.report}</pre>}
            </>
          )}
        </div>
      </section>
    </main>
  )
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div className="min-w-0 rounded-btn bg-base px-3 py-2"><div className="text-xs text-secondary">{label}</div><div className="mt-1 truncate text-sm font-semibold tabular-nums text-foreground" title={value}>{value}</div></div>
}

function OutcomeBadge({ outcome }: { outcome: ForecastOutcome }) {
  const tone = outcome === 'hit' ? 'bg-emerald-500/10 text-emerald-600' : outcome === 'missed' ? 'bg-amber-500/10 text-amber-600' : 'bg-rose-500/10 text-rose-600'
  return <span className={`rounded-full px-2 py-1 text-xs font-medium ${tone}`}>{outcomeCopy[outcome]}</span>
}
