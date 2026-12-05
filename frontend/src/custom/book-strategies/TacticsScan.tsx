import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Bell, ScanLine } from 'lucide-react'
import { Link } from 'react-router-dom'
import { openStockPreview } from '@/extensions/stockPreview'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { EXIT_SYMBOL, ExitReminder, type ExitCandidate } from './ExitReminder'

const TACTICS = [
  { id: 'book_tactics_c1_keypoint_daily', description: '近期创高后连续走弱，用日线最高价核对是否触及前高突破阈值。', name: '关键点买入', timeframe: '1d', rule: 'C1' },
  { id: 'book_tactics_c2_opening_gap_30m', description: '高开后观察完整的开盘 30 分钟，再识别区间突破。', name: '开盘 30 分钟突破', timeframe: '1m', rule: 'C2' },
  { id: 'book_tactics_c3_tail_breakout', description: '正市最后 45 分钟识别向上突破，整理窗口按实际交易分钟计。', name: '尾市突破', timeframe: '1m', rule: 'C3' },
] as const

type Tactic = typeof TACTICS[number]

function candidateDetails(row: { last_datetime?: unknown; trigger_price?: unknown; protection_price?: unknown; raw_protection_price?: unknown }) {
  const time = typeof row.last_datetime === 'string' ? row.last_datetime.match(/[T ](\d{2}:\d{2})/)?.[1] : undefined
  const price = (value: unknown) => typeof value === 'number' && Number.isFinite(value) && value > 0 ? value.toFixed(4) : null
  const trigger = price(row.trigger_price)
  const rawProtection = price(row.raw_protection_price)
  const protection = price(row.protection_price)
  const protectionText = rawProtection ? `未复权保护位 ${rawProtection}` : protection && `前复权保护参考 ${protection}`
  return [time, trigger && `前复权触发参考 ${trigger}`, protectionText].filter(Boolean).join(' · ')
}

export function TacticsScan() {
  const client = useQueryClient()
  const [exitCandidate, setExitCandidate] = useState<ExitCandidate | null>(null)
  const strategies = useQuery({
    queryKey: QK.screenerStrategies('stock', 'all'),
    queryFn: () => api.screenerStrategies('stock', 'all'), retry: false, staleTime: 60_000,
  })
  const pool = useQuery({ queryKey: QK.strategyPool, queryFn: ({ signal }) => api.strategyPoolSnapshot(signal), retry: false, staleTime: 60_000 })
  const scan = useMutation({
    mutationFn: (strategy: Tactic) => api.screenerRunPreset(strategy.id, undefined, undefined, undefined, 'stock', strategy.timeframe),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['screener-cached'] }),
  })
  const available = new Set(strategies.data?.presets.map(strategy => strategy.id))
  const result = scan.data

  return (
    <section aria-labelledby="book-tactics-title" className="rounded-card border border-border bg-surface p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="book-tactics-title" className="font-semibold text-foreground">A 股战术扫描</h2>
        <Link to="/screener" className="text-sm text-accent hover:underline">打开策略库</Link>
      </div>
      <p className="mt-1 text-sm leading-relaxed text-secondary">使用最近可用的本地行情，结果标注所用交易日。分钟时间窗按 A 股连续交易时段换算，出场提醒使用未复权价。</p>
      <div className="mt-3 grid gap-2 lg:grid-cols-3">
        {TACTICS.map(tactic => {
          const archived = pool.data?.meta[tactic.id]?.archived
          const pending = scan.isPending && scan.variables?.id === tactic.id
          const status = strategies.isError || pool.isError ? '策略状态读取失败' : strategies.isPending || pool.isPending ? '读取策略状态'
            : archived ? '已归档' : !available.has(tactic.id) ? '尚未安装' : null
          return <article key={tactic.id} className="flex min-w-0 flex-col rounded-btn border border-border p-3">
            <div className="flex flex-wrap items-baseline justify-between gap-x-2">
              <h3 className="text-sm font-medium text-foreground">{tactic.name}</h3>
              <span className="text-xs text-muted">{tactic.rule} · {tactic.timeframe === '1d' ? '日线' : '分钟'}</span>
            </div>
            <p className="mb-3 mt-1 flex-1 text-xs leading-relaxed text-secondary">{tactic.description}</p>
            <button type="button" disabled={!!status || scan.isPending} onClick={() => scan.mutate(tactic)}
              aria-label={`扫描${tactic.name}`}
              className="inline-flex w-fit items-center gap-1.5 rounded-btn border border-border px-2.5 py-1.5 text-xs text-accent disabled:text-muted">
              <ScanLine className="h-3.5 w-3.5" aria-hidden />{status ?? (pending ? '扫描中…' : '运行扫描')}
            </button>
          </article>
        })}
      </div>
      {(strategies.isError || pool.isError) &&
        <button type="button" onClick={() => { void strategies.refetch(); void pool.refetch() }} className="mt-3 text-sm text-accent">重新读取策略状态</button>}
      {scan.isError && <p role="alert" className="mt-3 text-sm text-danger">{scan.error.message}</p>}
      {result && <section aria-label="战术扫描结果" className="mt-4 border-t border-border pt-3">
        <p role="status" className="text-sm text-secondary">{scan.variables?.name} · {result.as_of || '无可用行情日期'} · 命中 {result.total.toLocaleString('zh-CN')} 只</p>
        {result.total === 0 && scan.variables?.timeframe === '1m' &&
          <p className="mt-1 text-xs text-muted">分钟线缺段或日期不匹配时，该战术跳过计算。</p>}
        {result.rows.length > 0 && <ul className="mt-2 grid max-h-56 grid-cols-1 gap-1 overflow-y-auto sm:grid-cols-2 xl:grid-cols-3">
          {result.rows.map(row => <li key={row.symbol} className="flex items-center gap-1">
            <button type="button" onClick={() => openStockPreview({ symbol: row.symbol, name: row.name })}
              className="min-w-0 flex-1 rounded-btn px-2 py-1.5 text-left text-sm text-foreground hover:bg-elevated">
              <span className="block truncate">{row.name || row.symbol} <span className="text-xs text-muted">{row.name ? row.symbol : ''}</span></span>
              <span className="block text-xs text-muted">{candidateDetails(row)}</span>
            </button>
            {EXIT_SYMBOL.test(row.symbol) &&
              <button type="button" aria-label={`为${row.name || row.symbol}添加出场提醒`} title="出场提醒"
                className="inline-flex shrink-0 items-center gap-1 rounded-btn border border-border px-2 py-1.5 text-xs text-accent hover:bg-elevated"
                onClick={() => setExitCandidate({
                  symbol: row.symbol, name: row.name, protection_price: row.protection_price,
                  raw_protection_price: row.raw_protection_price, protection_basis: row.protection_basis,
                })}>
                <Bell aria-hidden className="h-3.5 w-3.5" />提醒
              </button>}
          </li>)}
        </ul>}
      </section>}
      {exitCandidate && <ExitReminder candidate={exitCandidate} onClose={() => setExitCandidate(null)} />}
    </section>
  )
}
