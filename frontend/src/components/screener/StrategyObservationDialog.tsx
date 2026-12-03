import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { LoaderCircle, Play, RotateCw } from 'lucide-react'
import { Modal } from '@/components/Modal'
import { DatePicker } from '@/components/DatePicker'
import { api, type StrategyObservationRow } from '@/lib/api'
import { QK } from '@/lib/queryKeys'

interface Props {
  onClose: () => void
  onPreview: (symbol: string, name: string) => void
}

function formatValue(value: number, unit: StrategyObservationRow['unit']): string {
  const formatted = value.toLocaleString('zh-CN', { maximumFractionDigits: 4 })
  return unit === 'percent' ? `${formatted}%` : unit === 'price' ? `${formatted} 元` : formatted
}

const COMPARISON_LABEL: Record<StrategyObservationRow['comparison'], string> = {
  gte: '≥',
  gt: '>',
  lte: '≤',
}

export function StrategyObservationDialog({ onClose, onPreview }: Props) {
  const [asOf, setAsOf] = useState('')
  const [strategyId, setStrategyId] = useState('')
  const [showResult, setShowResult] = useState(false)

  const strategiesQuery = useQuery({
    queryKey: QK.strategyObservationStrategies,
    queryFn: api.strategyObservationStrategies,
    staleTime: 60_000,
    retry: false,
  })
  const scanQuery = useQuery({
    queryKey: QK.strategyObservationScan(asOf || null, strategyId || null),
    queryFn: () => api.strategyObservationScan(asOf || null, strategyId || null),
    enabled: false,
    retry: false,
  })

  const runScan = async () => {
    setShowResult(false)
    await scanQuery.refetch()
    setShowResult(true)
  }

  const data = showResult && !scanQuery.isError ? scanQuery.data : undefined
  const errorText = scanQuery.error instanceof Error ? scanQuery.error.message : '请求失败，请重试。'

  return (
    <Modal onClose={onClose} ariaLabel="条件观察" panelClassName="w-[94vw] max-w-5xl max-h-[90vh] overflow-hidden rounded-card border border-border bg-surface shadow-xl">
      <div className="flex max-h-[90vh] flex-col">
        <header className="flex items-start justify-between gap-4 border-b border-border px-5 py-4">
          <div>
            <h2 className="text-base font-semibold text-foreground">条件观察</h2>
            <p className="mt-1 text-xs text-muted">只读观察名单：每条记录显示一道未达标条件、实际值和原策略门槛。</p>
          </div>
          <button type="button" onClick={onClose} aria-label="关闭条件观察" className="rounded-btn px-2 py-1 text-sm text-muted hover:bg-elevated hover:text-foreground">关闭</button>
        </header>

        <div className="flex flex-wrap items-end gap-3 border-b border-border px-5 py-4">
          <div className="flex min-w-44 flex-col gap-1 text-xs text-secondary">
            <span>交易日</span>
            <div className="flex items-center gap-2">
              <DatePicker
                value={asOf}
                onChange={date => { if (!scanQuery.isFetching) { setAsOf(date); setShowResult(false) } }}
                placeholder="最近可用交易日"
                align="left"
              />
              {asOf && <button type="button" onClick={() => { setAsOf(''); setShowResult(false) }}
                disabled={scanQuery.isFetching} className="text-accent hover:underline disabled:opacity-50">
                回到最近
              </button>}
            </div>
          </div>
          <label className="flex min-w-52 flex-col gap-1 text-xs text-secondary">
            策略
            <select
              value={strategyId}
              disabled={scanQuery.isFetching || strategiesQuery.isLoading || strategiesQuery.isError}
              onChange={event => { setStrategyId(event.target.value); setShowResult(false) }}
              className="h-8 rounded-input border border-border bg-base px-2 text-xs text-foreground focus:border-accent focus:outline-none disabled:opacity-50"
            >
              <option value="">全部已接入策略</option>
              {(strategiesQuery.data?.strategies ?? []).map(strategy => (
                <option key={strategy.strategy_id} value={strategy.strategy_id}>{strategy.name}</option>
              ))}
            </select>
          </label>
          <button
            type="button"
            onClick={() => void runScan()}
            disabled={scanQuery.isFetching || strategiesQuery.isLoading}
            className="inline-flex h-8 items-center gap-1.5 rounded-btn bg-accent px-3 text-xs font-medium text-white transition-colors hover:bg-accent/90 disabled:cursor-wait disabled:opacity-50"
          >
            {scanQuery.isFetching ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
            {scanQuery.isFetching ? '扫描中…' : '运行观察'}
          </button>
          {strategiesQuery.isLoading && <span role="status" className="text-xs text-muted">正在读取策略清单…</span>}
          {strategiesQuery.isError && (
            <div className="flex flex-wrap items-center gap-2 text-xs text-danger">
              <span>{strategiesQuery.error instanceof Error ? strategiesQuery.error.message : '策略清单读取失败'}</span>
              <button type="button" onClick={() => void strategiesQuery.refetch()} className="inline-flex items-center gap-1 rounded-btn border border-danger/30 px-2 py-1 hover:bg-danger/10">
                <RotateCw className="h-3 w-3" />重试
              </button>
            </div>
          )}
          {!strategiesQuery.isLoading && !strategiesQuery.isError && strategiesQuery.data?.strategies.length === 0 && (
            <span className="text-xs text-muted">暂无可选策略</span>
          )}
        </div>

        <div className="min-h-0 flex-1 overflow-auto px-5 py-4">
          {!showResult && !scanQuery.isFetching && (
            <p className="py-8 text-center text-sm text-muted">点击「运行观察」生成名单。</p>
          )}
          {scanQuery.isFetching && (
            <div role="status" className="flex items-center justify-center gap-2 py-10 text-sm text-secondary">
              <LoaderCircle className="h-4 w-4 animate-spin" />正在扫描条件观察名单…
            </div>
          )}
          {showResult && scanQuery.isError && (
            <div role="alert" className="rounded-btn border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger">
              {errorText}
            </div>
          )}
          {data && (
            <>
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-secondary">观察日期 <span className="font-medium text-foreground">{data.as_of}</span></p>
                <p className="text-xs text-muted">共 {data.rows.length} 条</p>
              </div>
              {data.strategies.length > 0 && (
                <div className="mb-4 flex flex-wrap gap-2" aria-label="策略扫描状态">
                  {data.strategies.map(strategy => (
                    <div key={strategy.strategy_id} className="rounded-btn border border-border bg-base px-2.5 py-1.5 text-xs">
                      <span className="text-secondary">{strategy.name}</span>
                      <span className="ml-2 font-medium tabular-nums text-foreground">{strategy.count}</span>
                      {strategy.issue && <span className="ml-2 text-danger">{strategy.issue}</span>}
                    </div>
                  ))}
                </div>
              )}
              {data.rows.length === 0 ? (
                <p className="rounded-btn border border-dashed border-border py-8 text-center text-sm text-muted">没有接近策略条件的标的。</p>
              ) : (
                <div className="max-h-[48vh] overflow-auto rounded-btn border border-border">
                  <table className="w-full min-w-[680px] border-collapse text-left text-xs">
                    <thead className="sticky top-0 bg-elevated text-[11px] text-muted">
                      <tr>
                        <th className="px-3 py-2 font-medium">标的</th>
                        <th className="px-3 py-2 font-medium">策略</th>
                        <th className="px-3 py-2 font-medium">接近条件</th>
                        <th className="px-3 py-2 font-medium">当前值 / 阈值</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/70">
                      {data.rows.map(row => (
                        <tr key={`${row.strategy_id}:${row.symbol}`} className="hover:bg-elevated/50">
                          <td className="px-3 py-2">
                            <button
                              type="button"
                              aria-label={`查看 ${row.name || row.symbol}（${row.symbol}）行情`}
                              onClick={() => onPreview(row.symbol, row.name)}
                              className="text-left text-accent hover:underline"
                            >
                              <span className="block font-medium">{row.name || row.symbol}</span>
                              <span className="mt-0.5 block font-mono text-[10px] text-muted">{row.symbol}</span>
                            </button>
                          </td>
                          <td className="px-3 py-2 text-secondary">{row.strategy_name}</td>
                          <td className="max-w-[360px] px-3 py-2 text-secondary">{row.condition}</td>
                          <td className="whitespace-nowrap px-3 py-2 font-mono tabular-nums text-foreground">
                            {formatValue(row.actual, row.unit)} <span className="text-muted">/ {COMPARISON_LABEL[row.comparison]} {formatValue(row.threshold, row.unit)}</span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </Modal>
  )
}
