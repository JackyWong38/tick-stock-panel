import { Gauge } from 'lucide-react'
import { Link } from 'react-router-dom'
import type { MarketPositionSignal } from '@/lib/api'

const STANCE = {
  attack: { label: '进攻', color: 'text-bull', band: 'bg-bull' },
  neutral: { label: '中性', color: 'text-foreground', band: 'bg-accent' },
  defense: { label: '防守', color: 'text-bear', band: 'bg-bear' },
}
const SOURCE = { live: '盘中全市场', historical: '历史回看', snapshot: '最近市场快照' }

export function MarketPositionCard({ signal }: { signal?: MarketPositionSignal }) {
  if (!signal) return null
  const posture = signal.stance && STANCE[signal.stance]
  const band = signal.range
  const time = signal.quote_at_ms && new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).format(signal.quote_at_ms)
  return (
    <section aria-labelledby="market-position-title" className="mb-1.5 rounded-card border border-border bg-surface px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <h2 id="market-position-title" className="inline-flex items-center gap-2 font-semibold text-foreground">
          <Gauge className="size-4 text-accent" aria-hidden="true" /> 市场仓位参考
        </h2>
        <span className="tabular-nums text-muted">{SOURCE[signal.source]}{signal.as_of ? ` · ${signal.as_of}` : ''}{time ? ` ${time}` : ''}</span>
      </div>
      {posture && band ? (
        <div className="mt-3 grid gap-4 md:grid-cols-[minmax(12rem,1fr)_2fr]">
          <div>
            <div className="flex flex-wrap items-baseline gap-3">
              <span className={`text-xl font-semibold tabular-nums ${posture.color}`}>{band[0].toFixed(2)}%–{band[1].toFixed(2)}%</span>
              <span className={`text-sm font-medium ${posture.color}`}>{posture.label}</span>
            </div>
            <div className="relative mt-2 h-1.5 rounded-full bg-elevated" aria-hidden="true">
              <span className={`absolute inset-y-0 rounded-full ${posture.band}`} style={{ left: `${band[0]}%`, width: `${band[1] - band[0]}%` }} />
            </div>
            <div className="mt-1 text-[11px] text-muted">下一交易时段 · A股权益仓位</div>
          </div>
          <dl className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            {signal.factors.map(factor => (
              <div key={factor.label} className="rounded-btn bg-elevated px-3 py-2">
                <dt className="text-[11px] text-muted">{factor.label}</dt>
                <dd className={`text-sm font-medium tabular-nums ${factor.vote > 0 ? 'text-bull' : factor.vote < 0 ? 'text-bear' : 'text-secondary'}`}>
                  {factor.value.toFixed(2)}%
                </dd>
              </div>
            ))}
          </dl>
        </div>
      ) : <p className="mt-2 text-xs text-secondary">{signal.reason || '暂无可用的仓位参考'}</p>}
      <div className="mt-2 flex flex-wrap items-start justify-between gap-2 text-[11px]">
        <details className="text-muted">
          <summary className="cursor-pointer">仓位规则</summary>
          <p className="mt-1 max-w-3xl">
            净上涨家数占比达到 ±20%、个股中位涨跌达到 ±0.3%、20日线上占比达到 55% 或不高于 40% 时，对应指标投偏强或偏弱票。
            每项各投一票，净偏强至少两票为进攻，净偏弱至少两票为防守，其余为中性。区间是规则参考。
          </p>
        </details>
        <Link to="/market-events" className="text-accent hover:underline">查看事件与消息</Link>
      </div>
    </section>
  )
}
