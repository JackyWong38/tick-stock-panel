import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertCircle, ChevronLeft, ChevronRight, RefreshCw } from 'lucide-react'
import { ErrorState } from '@/components/ErrorState'
import { EmptyState } from '@/components/EmptyState'
import { getForecastReview, getLiveForecast, getPreviousForecastReview, limitForecastKeys, formatForecastProbability, type ForecastOutcome, type ForecastReview, type ForecastReviewState } from './client'

const PAGE_SIZE = 25
type ReviewMode = 'history' | 'previous'

const stateCopy: Record<'ready' | 'warming' | 'stale', string> = {
  ready: '预测就绪',
  warming: '模型预热中',
  stale: '快照已过期',
}

const outcomeCopy: Record<ForecastOutcome, string> = {
  hit: '预测成功',
  missed: '漏掉涨停',
  false_positive: '预测后未涨停',
  pending: '待行情核验',
}

const reviewStateCopy: Record<ForecastReviewState, string> = {
  settled: '已结算',
  pending: '待行情核验',
  unavailable: '暂无快照',
}

function percent(value: number): string {
  return `${(value * 100).toFixed(1)}%`
}

function DisplayDate({ value }: { value: string | null }) {
  return <>{value || '—'}</>
}

function pageItems<T>(items: readonly T[], page: number): T[] {
  return items.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE)
}

function PageControls({
  page,
  pages,
  total,
  testId,
  onPageChange,
}: {
  page: number
  pages: number
  total: number
  testId: string
  onPageChange: (page: number) => void
}) {
  if (total <= PAGE_SIZE) return null
  const start = page * PAGE_SIZE + 1
  const end = Math.min((page + 1) * PAGE_SIZE, total)
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-3 py-2 text-xs text-secondary">
      <span>显示 {start}–{end} / {total} 条 · 第 {page + 1} / {pages} 页</span>
      <div className="flex gap-2">
        <button type="button" data-testid={`${testId}-previous`} disabled={page === 0} onClick={() => onPageChange(page - 1)} className="inline-flex h-8 items-center gap-1 rounded-btn border border-border px-2 disabled:opacity-40">
          <ChevronLeft className="h-3.5 w-3.5" />上一页
        </button>
        <button type="button" data-testid={`${testId}-next`} disabled={page + 1 >= pages} onClick={() => onPageChange(page + 1)} className="inline-flex h-8 items-center gap-1 rounded-btn border border-border px-2 disabled:opacity-40">
          下一页<ChevronRight className="h-3.5 w-3.5" />
        </button>
      </div>
    </div>
  )
}

function Reasons({ reasons, fallback }: { reasons?: string[]; fallback: string }) {
  return reasons?.length ? (
    <ul className="space-y-1 text-xs leading-5 text-secondary">
      {reasons.map((reason, index) => <li key={`${index}-${reason}`}>{reason}</li>)}
    </ul>
  ) : <span className="text-xs text-secondary">{fallback}</span>
}

function reviewCounts(review: ForecastReview | undefined) {
  const rows = review?.rows ?? []
  const count = (outcome: ForecastOutcome) => rows.filter(row => row.outcome === outcome).length
  return review?.counts ?? {
    hit: count('hit'),
    missed: count('missed'),
    false_positive: count('false_positive'),
    pending: count('pending'),
  }
}

function ReviewSummary({ review, state }: { review: ForecastReview; state: ForecastReviewState }) {
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-secondary">
      <span>预测特征日 {review.feature_date ?? '—'} · 目标交易日 {review.date ?? '—'}</span>
      <span className={`rounded-full px-2 py-1 font-medium ${state === 'settled' ? 'bg-emerald-500/10 text-emerald-600' : 'bg-amber-500/10 text-amber-600'}`}>{reviewStateCopy[state]}</span>
      {review.threshold != null && <span>候选门槛严格超过 {percent(review.threshold)}</span>}
    </div>
  )
}

export function LimitForecast() {
  const [selectedDate, setSelectedDate] = useState('')
  const [reviewMode, setReviewMode] = useState<ReviewMode>('history')
  const [candidateSearch, setCandidateSearch] = useState('')
  const [candidatePage, setCandidatePage] = useState(0)
  const [reviewPage, setReviewPage] = useState(0)
  const live = useQuery({
    queryKey: limitForecastKeys.live(),
    queryFn: () => getLiveForecast(),
    refetchInterval: 20_000,
    refetchIntervalInBackground: false,
    staleTime: 10_000,
  })
  const review = useQuery({
    queryKey: reviewMode === 'previous' ? limitForecastKeys.previousReview() : limitForecastKeys.review(selectedDate || undefined),
    queryFn: () => reviewMode === 'previous' ? getPreviousForecastReview() : getForecastReview(selectedDate || undefined),
    staleTime: 60_000,
    refetchInterval: 60_000,
  })

  if (live.isError) {
    return <div className="mx-auto max-w-4xl p-6"><ErrorState hint={live.error instanceof Error ? live.error.message : '预测接口暂时不可用'} onRetry={() => void live.refetch()} /></div>
  }

  const snapshot = live.data
  const results = review.data
  const coverage = snapshot && snapshot.universe > 0 ? snapshot.covered / snapshot.universe : 0
  const threshold = snapshot?.threshold ?? 0.20
  const rankedCandidates = (snapshot?.rows ?? [])
    .map((row, index) => ({ row, rank: index + 1 }))
    .filter(({ row }) => row.probability > threshold)
  const search = candidateSearch.trim().toLocaleLowerCase()
  const filteredCandidates = search ? rankedCandidates.filter(({ row }) => (
    `${row.name} ${row.symbol} ${(row.reasons ?? []).join(' ')}`.toLocaleLowerCase().includes(search)
  )) : rankedCandidates
  const candidatePages = Math.max(1, Math.ceil(filteredCandidates.length / PAGE_SIZE))
  const visibleCandidatePage = Math.min(candidatePage, candidatePages - 1)
  const visibleCandidates = pageItems(filteredCandidates, visibleCandidatePage)
  const counts = reviewCounts(results)
  const settled = counts.hit + counts.missed + counts.false_positive
  const reviewRows = results?.rows ?? []
  const reviewPages = Math.max(1, Math.ceil(reviewRows.length / PAGE_SIZE))
  const visibleReviewPage = Math.min(reviewPage, reviewPages - 1)
  const visibleReviewRows = pageItems(reviewRows, visibleReviewPage)
  const actualReviewState = results?.state ?? (results?.rows.length ? 'settled' : 'unavailable')

  return (
    <main className="mx-auto flex h-full w-full max-w-[100rem] flex-col gap-5 overflow-auto p-4 sm:p-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-foreground">下一交易日涨停概率</h1>
          <p className="mt-1 text-sm text-secondary">概率是盘中模型估计；涨停与否以目标交易日收盘行情核验。</p>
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
          <h2 className="font-semibold text-foreground">当前候选</h2>
          {snapshot && <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${snapshot.state === 'ready' ? 'bg-emerald-500/10 text-emerald-600' : 'bg-amber-500/10 text-amber-600'}`}>{stateCopy[snapshot.state]}</span>}
        </div>
        <p className="mt-1 text-xs leading-5 text-secondary">
          {snapshot?.snapshot_kind === 'intraday' ? '盘中快照' : snapshot?.snapshot_kind === 'close' ? '收盘快照' : '预测快照'}使用特征日可取得的数据。目标为 <DisplayDate value={snapshot?.target_date ?? null} /> 下一交易日收盘涨停。
          特征日期 <DisplayDate value={snapshot?.feature_date ?? null} />，更新时间 <DisplayDate value={snapshot?.as_of ?? null} />。
        </p>
        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Metric label="全市场覆盖" value={snapshot ? `${snapshot.covered.toLocaleString()} / ${snapshot.universe.toLocaleString()}` : '—'} />
          <Metric label="覆盖率" value={snapshot ? percent(coverage) : '—'} />
          <Metric label={`严格超过 ${percent(threshold)}`} value={rankedCandidates.length.toLocaleString()} />
          <Metric label="模型版本" value={snapshot?.model_version ?? '—'} />
        </div>
        {live.isLoading ? <div className="py-10 text-center text-sm text-secondary">正在读取盘中预测…</div> : !rankedCandidates.length ? (
          <div className="mt-4"><EmptyState title={`暂无严格超过 ${percent(threshold)} 的候选`} hint="快照按当前门槛返回全市场候选；概率是估计值，不代表已实现涨停。" /></div>
        ) : (
          <div className="mt-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <label className="flex min-w-56 flex-1 items-center gap-2 text-xs text-secondary" htmlFor="forecast-search">
                搜索股票或预测理由
                <input id="forecast-search" type="search" value={candidateSearch} onChange={event => { setCandidateSearch(event.target.value); setCandidatePage(0) }} placeholder="名称、代码或理由" className="h-9 min-w-0 flex-1 rounded-btn border border-border bg-base px-3 text-sm text-foreground placeholder:text-secondary" />
              </label>
              <span className="text-xs text-secondary">{filteredCandidates.length.toLocaleString()} / {rankedCandidates.length.toLocaleString()} 个候选 · 每页 {PAGE_SIZE} 只</span>
            </div>
            {filteredCandidates.length ? <div className="max-h-[65vh] overflow-auto rounded-btn border border-border">
              <table className="w-full min-w-[60rem] text-left text-sm">
                <thead className="sticky top-0 z-10 border-b border-border bg-elevated text-xs text-secondary"><tr><th className="px-3 py-2">排名</th><th className="px-3 py-2">股票</th><th className="px-3 py-2">下一交易日收盘涨停概率</th><th className="px-3 py-2">历史样本</th><th className="px-3 py-2">本次预测理由</th></tr></thead>
                <tbody>{visibleCandidates.map(({ row, rank }) => <tr key={row.symbol} className="border-b border-border/60 last:border-0 align-top">
                  <td className="px-3 py-3 tabular-nums text-secondary">{rank}</td>
                  <td className="px-3 py-3 font-medium text-foreground">{row.name}<span className="ml-2 font-mono text-xs text-secondary">{row.symbol}</span></td>
                  <td className="px-3 py-3 font-semibold tabular-nums text-accent">{formatForecastProbability(row.probability) ?? '—'}</td>
                  <td className="px-3 py-3 tabular-nums text-secondary">{row.samples.toLocaleString()}</td>
                  <td className="max-w-2xl px-3 py-3"><Reasons reasons={row.reasons} fallback="此快照未提供逐股理由；请查看下方方法说明。" /></td>
                </tr>)}</tbody>
              </table>
              <PageControls page={visibleCandidatePage} pages={candidatePages} total={filteredCandidates.length} testId="candidate" onPageChange={setCandidatePage} />
            </div> : <EmptyState title="没有匹配的股票" hint="试试更短的名称、代码或理由关键词。" />}
          </div>
        )}
      </section>

      <section className="rounded-card border border-border bg-surface p-4 sm:p-5" aria-label="预测复盘">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div><h2 className="font-semibold text-foreground">预测复盘</h2><p className="mt-1 text-xs text-secondary">预测概率与真实结果分开展示；上一交易日的未结算记录保留为待核验。</p></div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-btn border border-border p-1" aria-label="复盘范围">
              <button type="button" aria-pressed={reviewMode === 'history'} onClick={() => { setReviewMode('history'); setReviewPage(0) }} className={`rounded px-2.5 py-1.5 text-xs ${reviewMode === 'history' ? 'bg-elevated text-foreground' : 'text-secondary'}`}>历史复盘</button>
              <button type="button" aria-pressed={reviewMode === 'previous'} onClick={() => { setReviewMode('previous'); setReviewPage(0) }} className={`rounded px-2.5 py-1.5 text-xs ${reviewMode === 'previous' ? 'bg-elevated text-foreground' : 'text-secondary'}`}>上一交易日快照</button>
            </div>
            {reviewMode === 'history' && <label className="flex items-center gap-2 text-xs text-secondary">核验日期
              <select className="h-9 rounded-btn border border-border bg-base px-2 text-sm text-foreground" value={selectedDate} onChange={event => { setSelectedDate(event.target.value); setReviewPage(0) }}>
                <option value="">最近已核验快照</option>
                {(results?.dates ?? []).map(date => <option key={date} value={date}>{date}</option>)}
              </select>
            </label>}
          </div>
        </div>
        {review.isError ? <div className="mt-4 flex items-center gap-2 text-sm text-danger"><AlertCircle className="h-4 w-4" />读取复盘失败</div> : review.isLoading ? <div className="py-8 text-center text-sm text-secondary">正在读取复盘…</div> : results && !results.rows.length ? (
          <div className="mt-4">
            <ReviewSummary review={results} state={actualReviewState} />
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Metric label={outcomeCopy.hit} value={counts.hit.toLocaleString()} />
              <Metric label={outcomeCopy.missed} value={counts.missed.toLocaleString()} />
              <Metric label={outcomeCopy.false_positive} value={counts.false_positive.toLocaleString()} />
              <Metric label={outcomeCopy.pending} value={counts.pending.toLocaleString()} />
            </div>
            <div className="mt-3"><EmptyState
              title={results.threshold != null ? `该快照没有股票严格超过 ${percent(results.threshold)} 门槛` : reviewMode === 'previous' ? '暂无上一交易日候选快照' : '暂无已核验快照'}
              hint={results.state === 'pending' ? '上一交易日快照已记录，但没有股票超过当时门槛；目标交易日仍待收盘核验。' : results.state === 'settled' ? '该历史快照没有候选记录；上方计数为收盘核验结果。' : reviewMode === 'previous' ? '没有可用的上一交易日快照记录。' : '选择已有日期查看原始预测和收盘后的真实结果。'}
            /></div>
          </div>
        ) : !results?.rows.length ? (
          <div className="mt-4"><EmptyState title={reviewMode === 'previous' ? '暂无上一交易日候选快照' : '暂无已核验快照'} hint={reviewMode === 'previous' ? '上一交易日快照仅保留当时已记录的候选，目标日收盘前可能仍待核验。' : '选择已有日期查看原始预测和收盘后的真实结果。'} /></div>
        ) : (
          <>
            <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-secondary">
              <span>预测特征日 {results.feature_date ?? '—'} · 目标交易日 {results.date ?? '—'}</span>
              <span className={`rounded-full px-2 py-1 font-medium ${actualReviewState === 'settled' ? 'bg-emerald-500/10 text-emerald-600' : 'bg-amber-500/10 text-amber-600'}`}>{reviewStateCopy[actualReviewState]}</span>
              {results.threshold != null && <span>候选门槛严格超过 {percent(results.threshold)}</span>}
            </div>
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
              <Metric label={outcomeCopy.hit} value={counts.hit.toLocaleString()} />
              <Metric label={outcomeCopy.missed} value={counts.missed.toLocaleString()} />
              <Metric label={outcomeCopy.false_positive} value={counts.false_positive.toLocaleString()} />
              <Metric label={outcomeCopy.pending} value={counts.pending.toLocaleString()} />
              <Metric label="已结算命中率" value={counts.hit + counts.false_positive ? percent(counts.hit / (counts.hit + counts.false_positive)) : '—'} />
              <Metric label="已结算涨停召回率" value={settled ? percent(counts.hit / settled) : '—'} />
            </div>
            <div className="mt-3 max-h-[55vh] overflow-auto rounded-btn border border-border">
              <table className="w-full min-w-[48rem] text-left text-sm"><thead className="sticky top-0 z-10 bg-elevated text-xs text-secondary"><tr><th className="px-3 py-2">股票</th><th className="px-3 py-2">预测概率</th><th className="px-3 py-2">收盘核验结果</th><th className="px-3 py-2">预测时记录的理由</th></tr></thead>
                <tbody>{visibleReviewRows.map((row, index) => <tr key={`${row.symbol}-${index}`} className="border-t border-border/60 align-top"><td className="px-3 py-2 text-foreground">{row.name}<span className="ml-2 font-mono text-xs text-secondary">{row.symbol}</span></td><td className="px-3 py-2 tabular-nums text-secondary">{formatForecastProbability(row.probability) ?? '—'}</td><td className="px-3 py-2"><OutcomeBadge outcome={row.outcome} /></td><td className="max-w-2xl px-3 py-2"><Reasons reasons={row.reasons} fallback="此快照未保存逐股理由。" /></td></tr>)}</tbody>
              </table>
              <PageControls page={visibleReviewPage} pages={reviewPages} total={reviewRows.length} testId="review" onPageChange={setReviewPage} />
            </div>
          </>
        )}
        {reviewMode === 'history' && <div className="mt-4 border-t border-border pt-4">
          <h3 className="text-sm font-semibold text-foreground">每周汇总校准分析</h3>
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
        </div>}
      </section>

      <section className="rounded-card border border-border bg-surface p-4 sm:p-5" aria-label="概率估算方法">
        <h2 className="font-semibold text-foreground">概率估算方法与使用边界</h2>
        <p className="mt-1 text-sm leading-6 text-secondary">当前概率来自历史结果分组和校准。每只股票表格中的理由取自该次预测实际记录的输入、证据和回退状态；旧快照缺少理由时会明确标出，不补造解释。</p>
        <ul className="mt-3 list-disc space-y-2 pl-5 text-sm leading-6 text-secondary">
          <li>基础分组参考封板、开板、接近涨停、上涨、下跌及其他形态，以历史同类结果形成先验，并向整体基准收缩；最多参考最近 65 个已完成交易日，在样本充分时加入 1 至 4 板连板分组。</li>
          <li>情绪变化对比上一交易日的上涨家数占比和炸板率。个股强度以全市场涨跌幅中位数为参照。行业轮动对比同一组行业成分股的相对强弱变化。</li>
          <li>量价承接代理结合价格在当日高低区间的位置、量比和触板回落。盘口资金流需要独立数据核验。行业成分按当日首次取得的快照冻结，逐股理由会标明每项信号参与计算还是仅供观察。</li>
          <li>模型版本中的 breadth 加入市场宽度，playbook 再加入换手与此前触板状态。context 对比情绪、个股强度和量价承接，context-sector 进一步纳入行业轮动。候选通过周度 Brier 分数、命中数和精确率检验后才启用。有缺项时使用经验证的可用条件估算。</li>
          <li>每条历史快照保留当时的候选门槛；是否命中按对应目标交易日收盘行情计算，不能把概率估计当作已实现涨停。</li>
          <li>每周 AI 分析汇总误差与校准表现。逐股概率由历史样本估算，复盘结果以目标交易日收盘核验为准。</li>
        </ul>
        <div className="mt-3 border-t border-border pt-3 text-xs leading-5 text-secondary">
          <span>公开资料仅作市场环境、换手和形态的定性参考，文章讨论周期不等同于次日预测；估计仍以本地历史样本校准为准：</span>{' '}
          <a href="https://www.tgb.cn/a/1ykB96e0NiT" target="_blank" rel="noreferrer" className="text-accent hover:underline">淘股吧：涨停家数与赚钱效应</a>{' · '}
          <a href="https://m.tgb.cn/a/1ykw3xy5m0B" target="_blank" rel="noreferrer" className="text-accent hover:underline">淘股吧：换手与市场阶段</a>{' · '}
          <a href="https://xueqiu.com/8304232987/280898326" target="_blank" rel="noreferrer" className="text-accent hover:underline">雪球：打板的常用买点</a>{' · '}
          <a href="https://xueqiu.com/3406694441/269269510" target="_blank" rel="noreferrer" className="text-accent hover:underline">雪球：弱转强浅析</a>{' · '}
          <a href="https://vaserviece.10jqka.com.cn/limitUp/index.html" target="_blank" rel="noreferrer" className="text-accent hover:underline">同花顺涨停助手</a>
        </div>
      </section>
    </main>
  )
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div className="min-w-0 rounded-btn bg-base px-3 py-2"><div className="text-xs text-secondary">{label}</div><div className="mt-1 truncate text-sm font-semibold tabular-nums text-foreground" title={value}>{value}</div></div>
}

function OutcomeBadge({ outcome }: { outcome: ForecastOutcome }) {
  const tone = outcome === 'hit' ? 'bg-emerald-500/10 text-emerald-600' : outcome === 'missed' ? 'bg-amber-500/10 text-amber-600' : outcome === 'pending' ? 'bg-sky-500/10 text-sky-600' : 'bg-rose-500/10 text-rose-600'
  return <span className={`rounded-full px-2 py-1 text-xs font-medium ${tone}`}>{outcomeCopy[outcome]}</span>
}
