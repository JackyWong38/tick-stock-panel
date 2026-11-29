import { useQuery } from '@tanstack/react-query'
import { ArrowUpRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import { formatForecastProbability, getLiveForecast, limitForecastKeys } from './client'

export function DashboardForecast() {
  const { data } = useQuery({
    queryKey: limitForecastKeys.live(),
    queryFn: () => getLiveForecast(),
    staleTime: 10_000,
    refetchInterval: 20_000,
    refetchIntervalInBackground: false,
  })
  return (
    <section className="rounded-card border border-border bg-surface px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-foreground">次交易日收盘涨停预测</h2>
        <Link to="/limit-forecast" className="inline-flex items-center gap-1 text-xs text-accent hover:underline">
          查看全市场预测与复盘 <ArrowUpRight className="h-3.5 w-3.5" />
        </Link>
      </div>
      {data?.state === 'ready' ? (
        data.rows.length ? (
          <ul className="mt-2 flex flex-wrap gap-2 text-xs">
            {data.rows.slice(0, 6).map(row => (
              <li key={row.symbol} className="rounded-btn border border-border px-2 py-1 tabular-nums">
                {row.name} <strong className="ml-1 text-accent">{formatForecastProbability(row.probability)}</strong>
              </li>
            ))}
          </ul>
        ) : <p className="mt-1 text-xs text-secondary">当前没有预测概率超过 40% 的股票。</p>
      ) : <p className="mt-1 text-xs text-secondary">等待新的盘中预测。历史预测和核验结果可在侧栏查看。</p>}
    </section>
  )
}
