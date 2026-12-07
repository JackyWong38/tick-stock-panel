import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowUpRight, BriefcaseBusiness, RefreshCw } from 'lucide-react'
import { Link } from 'react-router-dom'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { openStockPreview } from '@/extensions/stockPreview'
import type { AccountSummary, HoldingPosition, LatestHoldingsAccount } from './types'

function finite(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function money(value: number | null | undefined) {
  if (!finite(value)) return '未提供'
  return `¥${value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function signedMoney(value: number | null | undefined) {
  if (!finite(value)) return '未提供'
  const sign = value > 0 ? '+' : value < 0 ? '−' : ''
  return `${sign}¥${Math.abs(value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function signedPercent(value: number | null | undefined) {
  if (!finite(value)) return '未提供'
  const sign = value > 0 ? '+' : value < 0 ? '−' : ''
  return `${sign}${Math.abs(value).toLocaleString('zh-CN', { maximumFractionDigits: 4 })}%`
}

function tone(value: number | null | undefined) {
  return !finite(value) || value === 0 ? 'text-foreground' : value > 0 ? 'text-bull' : 'text-bear'
}

function returnSource(summary?: AccountSummary | null) {
  if (summary?.return_source === 'broker') return '券商显示'
  if (summary?.return_source === 'estimated') return '按总资产估算'
  return ''
}

function positionSource(summary?: AccountSummary | null) {
  if (summary?.position_source === 'broker') return '券商显示'
  if (summary?.position_source === 'derived') return '按总资产和市值估算'
  return ''
}

function marketValueSource(summary?: AccountSummary | null) {
  if (summary?.market_value_source === 'broker') return '券商显示'
  if (summary?.market_value_source === 'positions') return '按持仓现价汇总'
  return ''
}

function positionValue(position: HoldingPosition) {
  return finite(position.market_price) && finite(position.quantity)
    ? position.market_price * position.quantity
    : null
}

function isAccessDenied(error: unknown) {
  if (error == null || typeof error !== 'object' || !('status' in error)) return false
  return error.status === 401 || error.status === 403
}

function Metric({ label, value, hint, className = 'text-foreground' }: {
  label: string
  value: string
  hint?: string
  className?: string
}) {
  return (
    <div className="min-w-0 rounded-btn border border-border/60 bg-base/60 px-2.5 py-2">
      <p className="text-[10px] text-muted">{label}</p>
      <p className={`mt-0.5 truncate font-mono text-sm font-semibold tabular-nums ${className}`} title={value}>{value}</p>
      {hint && <p className="mt-0.5 truncate text-[9px] text-muted">{hint}</p>}
    </div>
  )
}

function PositionList({ account }: { account: LatestHoldingsAccount }) {
  const rows = [...account.positions]
    .map((position, index) => ({ position, index, value: positionValue(position) }))
    .sort((left, right) => (right.value ?? -Infinity) - (left.value ?? -Infinity) || left.index - right.index)
    .slice(0, 4)

  if (account.position_count === 0) {
    return <p className="mt-2 rounded-btn border border-dashed border-border px-2.5 py-2 text-[11px] text-secondary">该确认快照记录为空仓。</p>
  }
  if (!rows.length) {
    return <p className="mt-2 rounded-btn border border-dashed border-border px-2.5 py-2 text-[11px] text-secondary">持仓数量为 {account.position_count} 只，快照未提供持仓明细。</p>
  }

  return (
    <div className="mt-2 overflow-hidden rounded-btn border border-border/60">
      <div className="grid grid-cols-[minmax(0,1fr)_auto_auto] gap-2 bg-base/60 px-2.5 py-1.5 text-[9px] text-muted">
        <span>持仓前 {rows.length} 只 · 按估算市值排序</span><span className="text-right">股数</span><span className="text-right">估算市值</span>
      </div>
      <ul className="divide-y divide-border/50">
        {rows.map(({ position, value }) => (
          <li key={position.symbol} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-2 px-2.5 py-1.5 text-[10px]">
            <Link to={`/investment-review?symbol=${encodeURIComponent(position.symbol)}`} onClick={event => {
              if (openStockPreview({ symbol: position.symbol, name: position.name })) event.preventDefault()
            }} className="min-w-0 truncate text-accent hover:underline" title={`${position.name || position.symbol} ${position.symbol}`}>
              {position.name || position.symbol}<span className="ml-1 font-mono text-muted">{position.symbol}</span>
            </Link>
            <span className="font-mono tabular-nums text-secondary">{position.quantity.toLocaleString('zh-CN')}</span>
            <span className="text-right font-mono tabular-nums text-foreground">{money(value)}</span>
          </li>
        ))}
      </ul>
      <p className="border-t border-border/50 bg-base/40 px-2.5 py-1 text-[9px] text-muted">持仓市值按持仓数量 × 快照现价估算；缺少现价时显示“未提供”。</p>
    </div>
  )
}

export function DashboardHoldings() {
  const latest = useQuery({
    queryKey: QK.realHoldingsLatest,
    queryFn: ({ signal }) => api.realHoldingsLatest(signal),
    staleTime: 60_000,
    retry: false,
  })
  const accounts = latest.data?.accounts ?? []
  const accessDenied = latest.isError && isAccessDenied(latest.error)
  const [requestedAccount, setRequestedAccount] = useState<string>()
  const account = accessDenied ? undefined : accounts.find(item => item.account_id === requestedAccount) ?? accounts[0]
  const summary = account?.account_summary
  const marketValueHint = marketValueSource(summary)
  const positionHint = positionSource(summary)
  const pnlSource = returnSource(summary)

  return (
    <section aria-label="真实持仓概览" className="mb-1.5 min-w-0 rounded-card border border-border bg-surface/80 p-2.5 shadow-[0_1px_3px_hsl(var(--border)/0.2)] sm:p-3">
      <header className="mb-2 flex flex-wrap items-center justify-between gap-2 border-b border-border/70 pb-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-accent/10 text-accent"><BriefcaseBusiness className="h-4 w-4" /></span>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-foreground">真实持仓概览</h2>
            <p className="text-[10px] text-secondary">最近已确认快照</p>
          </div>
        </div>
        <div className="flex items-center gap-1">
          {!accessDenied && accounts.length > 1 && (
            <label className="flex items-center gap-1 text-[10px] text-muted">
              <span>账户</span>
              <select aria-label="选择真实持仓账户" value={account?.account_id ?? ''} onChange={event => setRequestedAccount(event.target.value)} className="max-w-36 rounded-btn border border-border bg-base px-2 py-1 text-[11px] text-foreground">
                {accounts.map(item => <option key={item.account_id} value={item.account_id}>{item.account_id}</option>)}
              </select>
            </label>
          )}
          <Link to="/real-holdings" className="inline-flex min-h-7 shrink-0 items-center gap-1 rounded-btn px-2 text-[11px] text-accent transition-colors hover:bg-accent/10">
            全部真实持仓 <ArrowUpRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </header>

      {latest.isLoading && !latest.data ? (
        <div role="status" className="py-4 text-center text-[11px] text-muted">正在读取已确认持仓…</div>
      ) : latest.isError && (!latest.data || accessDenied) ? (
        <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-btn border border-danger/20 bg-danger/5 px-2.5 py-2 text-[11px] text-danger">
          <span>真实持仓暂时无法读取，请前往持仓页面查看或重试。</span>
          <button type="button" onClick={() => void latest.refetch()} disabled={latest.isFetching} className="inline-flex items-center gap-1 rounded px-1.5 py-1 hover:bg-danger/10 disabled:opacity-50">
            <RefreshCw className={`h-3 w-3 ${latest.isFetching ? 'animate-spin' : ''}`} />重试
          </button>
        </div>
      ) : !accounts.length ? (
        <div className="rounded-btn border border-dashed border-border px-2.5 py-2 text-[11px] text-secondary">暂无已确认的真实持仓快照。</div>
      ) : account ? (
        <>
          {latest.isError && <p role="status" className="mb-2 text-[10px] text-warning">最新读取失败，当前显示上次成功取得的快照。</p>}
          <div className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-secondary">
            <span>账户 <strong className="font-medium text-foreground">{account.account_id}</strong></span>
            <span>最新已确认 <time className="font-mono text-foreground">{account.snapshot_date}</time></span>
            <span>{account.position_count} 只持仓</span>
          </div>
          <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4 xl:grid-cols-8">
            <Metric label="账户总资产" value={money(summary?.equity)} />
            <Metric label="持仓总市值" value={money(summary?.market_value)} hint={marketValueHint} />
            <Metric label="账户仓位" value={finite(summary?.position_pct) ? `${summary.position_pct.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}%` : '未提供'} hint={positionHint} />
            <Metric label="浮动盈亏" value={signedMoney(summary?.floating_pnl)} className={tone(summary?.floating_pnl)} />
            <Metric label="当日盈亏" value={signedMoney(summary?.daily_pnl)} className={tone(summary?.daily_pnl)} />
            <Metric label="当日盈亏比例" value={signedPercent(summary?.daily_return_pct)} hint={pnlSource} className={tone(summary?.daily_return_pct)} />
            <Metric label="可用资金" value={money(summary?.available_cash)} />
            <Metric label="可取资金" value={money(summary?.withdrawable_cash)} />
          </div>
          <PositionList account={account} />
        </>
      ) : null}
    </section>
  )
}
