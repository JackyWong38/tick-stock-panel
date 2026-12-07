import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Camera, ClipboardCheck, History, Plus, Trash2 } from 'lucide-react'
import { Link } from 'react-router-dom'
import { PageHeader } from '@/components/PageHeader'
import { api, ApiError } from '@/lib/api'
import { cnDateFromUtc } from '@/lib/format'
import { QK } from '@/lib/queryKeys'
import type { AccountSummary, AccountSummaryInput, ClosedPosition, HoldingsDetail, HoldingsInput, HoldingPosition, HoldingsOcr } from './types'

const input = 'min-w-0 rounded-btn border border-border bg-base px-2.5 py-1.5 text-sm text-foreground focus:border-accent focus:outline-none'
const button = 'inline-flex items-center justify-center gap-1.5 rounded-btn border border-border px-3 py-1.5 text-xs text-secondary hover:text-foreground disabled:opacity-50'
const primary = 'inline-flex items-center justify-center gap-1.5 rounded-btn bg-accent px-3.5 py-2 text-xs font-medium text-white disabled:opacity-50'
const section = 'rounded-card border border-border bg-surface p-4'
const statusLabels: Record<string, string> = {
  queued: '飞书待发送', sending: '飞书发送中', sent: '飞书已发送', failed: '飞书发送失败',
  not_configured: '飞书机器人未配置', suppressed_replacement: '复盘已修正，未重复推送',
}
const accountPattern = /^[a-zA-Z0-9_-]{1,40}$/
const symbolPattern = /^\d{6}\.(SH|SZ|BJ)$/
type DraftRow = { id: number; symbol: string; name: string; quantity: string; cost_price: string; market_price: string }
type ClosedDraft = { id: number; selected: boolean; symbol: string; name: string; daily_pnl: string; daily_return_pct: string }
type SummaryDraft = {
  equity: string
  market_value: string
  position_pct: string
  floating_pnl: string
  available_cash: string
  withdrawable_cash: string
  daily_pnl: string
  daily_return_pct: string
}

function draftPosition(row: HoldingsOcr['rows'][number], id: number): DraftRow {
  return {
    id, symbol: row.symbol, name: row.name ?? '', quantity: String(row.quantity ?? ''),
    cost_price: String(row.cost_price ?? ''), market_price: String(row.market_price ?? ''),
  }
}

function draftClosedPosition(row: ClosedPosition, id: number, selected = false): ClosedDraft {
  return {
    id, selected, symbol: row.symbol ?? '', name: row.name ?? '',
    daily_pnl: row.daily_pnl == null ? '' : String(row.daily_pnl),
    daily_return_pct: row.daily_return_pct == null ? '' : String(row.daily_return_pct),
  }
}

function draftSummary(summary?: AccountSummaryInput | AccountSummary | null): SummaryDraft {
  const returnIsEstimated = summary != null && 'return_source' in summary && summary.return_source === 'estimated'
  const positionIsDerived = summary != null && 'position_source' in summary && summary.position_source === 'derived'
  const marketValueIsDerived = summary != null && 'market_value_source' in summary && summary.market_value_source === 'positions'
  return {
    equity: summary?.equity == null ? '' : String(summary.equity),
    market_value: summary?.market_value == null || marketValueIsDerived ? '' : String(summary.market_value),
    position_pct: summary?.position_pct == null || positionIsDerived ? '' : String(summary.position_pct),
    floating_pnl: summary?.floating_pnl == null ? '' : String(summary.floating_pnl),
    available_cash: summary?.available_cash == null ? '' : String(summary.available_cash),
    withdrawable_cash: summary?.withdrawable_cash == null ? '' : String(summary.withdrawable_cash),
    daily_pnl: summary?.daily_pnl == null ? '' : String(summary.daily_pnl),
    daily_return_pct: summary?.daily_return_pct == null || returnIsEstimated ? '' : String(summary.daily_return_pct),
  }
}

function formatShares(value: number) {
  return value.toLocaleString('zh-CN')
}

function formatAmount(value?: number | null) {
  if (value == null) return '未提供'
  const amount = Math.abs(value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  return `${value > 0 ? '+' : value < 0 ? '−' : ''}¥${amount}`
}

function formatMoney(value?: number | null) {
  if (value == null) return '未提供'
  return `¥${value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function formatReturn(value?: number | null) {
  if (value == null) return '未提供'
  return `${value > 0 ? '+' : value < 0 ? '−' : ''}${Math.abs(value).toLocaleString('zh-CN', { maximumFractionDigits: 4 })}%`
}

function returnSourceLabel(summary?: AccountSummary | null) {
  if (summary?.return_source === 'broker') return '券商显示'
  if (summary?.return_source === 'estimated') return '按总资产估算'
  return ''
}

function positionSourceLabel(summary?: AccountSummary | null) {
  if (summary?.position_source === 'broker') return '券商显示'
  if (summary?.position_source === 'derived') return '按总资产和市值估算'
  return ''
}

function marketValueSourceLabel(summary?: AccountSummary | null) {
  if (summary?.market_value_source === 'broker') return '券商显示'
  if (summary?.market_value_source === 'positions') return '按持仓现价汇总'
  return ''
}

function hasSummaryValue(summary: SummaryDraft) {
  return Object.values(summary).some(value => value !== '')
}

function parseOptionalNumber(value: string): number | null | undefined {
  if (!value.trim()) return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : undefined
}

function reviewAction(prior: number, current: number) {
  if (!prior) return '新增持仓'
  if (!current) return '持仓归零'
  return current > prior ? '净增持' : '净减持'
}

function Review({ detail }: { detail: HoldingsDetail }) {
  const { snapshot, comparison, review, notification } = detail
  const accountSummary = snapshot.account_summary
  const closedPositions = snapshot.closed_positions ?? []
  return (
    <section className={section} aria-labelledby="holdings-review">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="holdings-review" className="font-semibold text-foreground">当日操作复盘</h2>
        <span className={`rounded-btn bg-elevated px-2 py-1 text-xs ${notification.status === 'sent' ? 'text-emerald-400' : 'text-secondary'}`} role="status">
          {statusLabels[notification.status] ?? notification.status}
        </span>
      </div>
      {notification.status === 'not_configured' && <Link to="/settings?tab=monitoring&highlight=webhooks" className="mt-2 inline-block text-xs text-accent hover:underline">配置飞书机器人</Link>}
      <div className="mt-3 grid grid-cols-2 gap-2 rounded-btn border border-border bg-elevated p-3 sm:grid-cols-4" aria-label="已确认账户概要">
        <div><p className="text-xs text-muted">账户总资产</p><p className="mt-1 font-semibold font-mono text-foreground">{formatMoney(accountSummary?.equity)}</p></div>
        <div><p className="text-xs text-muted">总持仓市值</p><p className="mt-1 font-semibold font-mono text-foreground">{formatMoney(accountSummary?.market_value)}</p><p className="text-[11px] text-muted">{marketValueSourceLabel(accountSummary)}</p></div>
        <div><p className="text-xs text-muted">仓位</p><p className="mt-1 font-semibold font-mono text-foreground">{accountSummary?.position_pct == null ? '未提供' : `${accountSummary.position_pct.toFixed(2)}%`}</p><p className="text-[11px] text-muted">{positionSourceLabel(accountSummary)}</p></div>
        <div><p className="text-xs text-muted">浮动盈亏</p><p className={`mt-1 font-semibold font-mono ${accountSummary?.floating_pnl == null ? 'text-muted' : accountSummary.floating_pnl > 0 ? 'text-bull' : accountSummary.floating_pnl < 0 ? 'text-bear' : 'text-foreground'}`}>{formatAmount(accountSummary?.floating_pnl)}</p></div>
        <div><p className="text-xs text-muted">可用资金</p><p className="mt-1 font-semibold font-mono text-foreground">{formatMoney(accountSummary?.available_cash)}</p></div>
        <div><p className="text-xs text-muted">可取资金</p><p className="mt-1 font-semibold font-mono text-foreground">{formatMoney(accountSummary?.withdrawable_cash)}</p></div>
        <div><p className="text-xs text-muted">当日总盈亏</p><p className={`mt-1 font-semibold font-mono ${accountSummary?.daily_pnl == null ? 'text-muted' : accountSummary.daily_pnl > 0 ? 'text-bull' : accountSummary.daily_pnl < 0 ? 'text-bear' : 'text-foreground'}`}>{formatAmount(accountSummary?.daily_pnl)}</p></div>
        <div><p className="text-xs text-muted">当日盈亏比例</p><p className="mt-1 font-semibold font-mono text-foreground">{formatReturn(accountSummary?.daily_return_pct)}</p><p className="text-[11px] text-muted">{returnSourceLabel(accountSummary)}</p></div>
      </div>
      {accountSummary?.return_source === 'estimated' && <p className="mt-1 text-[11px] leading-relaxed text-muted">盈亏比例由当日盈亏和总资产估算，现金转入转出可能造成差异。</p>}
      {closedPositions.length > 0 && <div className="mt-3 rounded-btn border border-border p-3">
        <h3 className="text-xs font-medium text-foreground">当日已确认卖出 <span className="ml-1 font-mono text-muted">{closedPositions.length} 只</span></h3>
        <ul className="mt-2 flex flex-wrap gap-2 text-xs">{closedPositions.map((closed, index) => <li key={`${closed.symbol}-${index}`} className="rounded-btn bg-elevated px-2 py-1 text-secondary">
          {closed.name && <span className="mr-1">{closed.name}</span>}<span className="font-mono">{closed.symbol}</span>
          {closed.daily_pnl != null && <span className="ml-2 font-mono">{formatAmount(closed.daily_pnl)}</span>}
          {closed.daily_return_pct != null && <span className="ml-1 font-mono">{formatReturn(closed.daily_return_pct)}</span>}
        </li>)}</ul>
        <p className="mt-2 text-[11px] leading-relaxed text-muted">确认记录表示当日卖出线索，不含准确卖出股数、成交价或成交时间。</p>
      </div>}
      <p className="mt-2 text-xs leading-relaxed text-muted">
        {comparison.is_baseline ? '这是该账户的首份持仓基线。下一次确认后可对比净变动。' : `对比 ${comparison.prior_date} 的已确认持仓。净变动只说明数量变化。`}
      </p>
      {comparison.changes.length > 0 ? (
        <div className="mt-3 overflow-x-auto rounded-btn border border-border">
          <table className="w-full min-w-[28rem] text-left text-xs">
            <thead className="bg-elevated text-muted"><tr><th className="px-3 py-2">标的</th><th className="px-3 py-2">推断</th><th className="px-3 py-2 text-right">上次</th><th className="px-3 py-2 text-right">本次</th><th className="px-3 py-2 text-right">净变动</th></tr></thead>
            <tbody>{comparison.changes.map(change => <tr key={change.symbol} className="border-t border-border">
              <th scope="row" className="px-3 py-2 font-medium text-foreground">{change.name && <span className="mr-2">{change.name}</span>}<span className="font-mono text-muted">{change.symbol}</span></th>
              <td className="px-3 py-2 text-secondary">{reviewAction(change.prior_quantity, change.current_quantity)}</td>
              <td className="px-3 py-2 text-right font-mono text-secondary">{formatShares(change.prior_quantity)}</td>
              <td className="px-3 py-2 text-right font-mono text-secondary">{formatShares(change.current_quantity)}</td>
              <td className={`px-3 py-2 text-right font-mono ${change.quantity_delta > 0 ? 'text-bull' : 'text-bear'}`}>
                {change.quantity_delta > 0 ? '+' : ''}{formatShares(change.quantity_delta)}
              </td>
            </tr>)}</tbody>
          </table>
        </div>
      ) : !comparison.is_baseline && <p className="mt-3 rounded-btn bg-elevated px-3 py-2 text-xs text-secondary">两次快照的持仓数量相同。</p>}
      <div className="mt-4 grid gap-3 lg:grid-cols-2">
        {([{ title: '做得好的地方', lines: review.strengths, color: 'text-emerald-400' },
           { title: '待改进或核对', lines: review.weaknesses, color: 'text-warning' }]).map(block => (
          <div key={block.title} className="rounded-btn bg-elevated p-3">
            <h3 className={`text-xs font-medium ${block.color}`}>{block.title}</h3>
            <ul className="mt-2 space-y-1.5 pl-4 text-xs leading-relaxed text-secondary">{block.lines.map((line, index) => <li key={index} className="list-disc">{line}</li>)}</ul>
          </div>
        ))}
      </div>
      {review.notes.map((note, index) => <p key={index} className="mt-2 text-xs leading-relaxed text-muted">{note}</p>)}
    </section>
  )
}

export function RealHoldingsPage() {
  const qc = useQueryClient()
  const today = cnDateFromUtc(new Date().toISOString())
  const [account, setAccount] = useState('main')
  const [accountInput, setAccountInput] = useState('main')
  const [day, setDay] = useState(today)
  const [rows, setRows] = useState<DraftRow[] | null>(null)
  const [closedRows, setClosedRows] = useState<ClosedDraft[] | null>(null)
  const [summary, setSummary] = useState<SummaryDraft | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [note, setNote] = useState('')
  const [ocrText, setOcrText] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [ocrBusy, setOcrBusy] = useState(false)
  const nextRow = useRef(0)
  const file = useRef<HTMLInputElement>(null)

  const status = useQuery({ queryKey: QK.realHoldingsStatus, queryFn: api.realHoldingsStatus, retry: false })
  const history = useQuery({ queryKey: QK.realHoldingsList(account), queryFn: () => api.realHoldingsSnapshots(account), retry: false })
  const detail = useQuery({
    queryKey: QK.realHoldingsDetail(account, day), retry: false,
    queryFn: async () => {
      try { return await api.realHoldingsDetail(account, day) }
      catch (err) { if (err instanceof ApiError && err.status === 404) return null; throw err }
    },
    refetchInterval: query => ['queued', 'sending'].includes(query.state.data?.notification.status ?? '') ? 2000 : false,
  })
  const save = useMutation({
    mutationFn: (body: HoldingsInput) => api.saveRealHoldings(account, day, { ...body, confirmation_note: note.trim() }),
    onSuccess: result => {
      qc.setQueryData(QK.realHoldingsDetail(account, day), result)
      void qc.invalidateQueries({ queryKey: QK.realHoldingsList(account) })
      void qc.invalidateQueries({ queryKey: QK.realHoldingsStatus })
      void qc.invalidateQueries({ queryKey: QK.realHoldingsLatest })
      clearEditor()
    },
    onError: err => setError(err.message),
  })
  const busy = ocrBusy || save.isPending
  const saved = detail.data?.snapshot
  const editing = rows !== null
  const canEdit = !detail.isPending && !detail.isError

  function clearEditor() {
    setRows(null)
    setClosedRows(null)
    setSummary(null)
    setConfirmed(false)
    setNote('')
    setOcrText('')
    setNotice('')
    setError('')
  }

  function switchDate(value: string) {
    if (!value || value > today) return
    clearEditor()
    setDay(value)
  }

  function beginEdit() {
    setRows((saved?.positions ?? []).map(row => draftPosition(row, ++nextRow.current)))
    setClosedRows((saved?.closed_positions ?? []).map(row => draftClosedPosition(row, ++nextRow.current, true)))
    setSummary(draftSummary(saved?.account_summary))
    setNote(saved?.confirmation_note ?? '')
    setConfirmed(false)
  }

  async function readFiles(files: File[]) {
    if (!files.length || busy || !canEdit) return
    setOcrBusy(true)
    setConfirmed(false)
    setError('')
    try {
      const results: HoldingsOcr[] = []
      const errors: string[] = []
      for (const item of files) {
        try { results.push(await api.realHoldingsOcr(item)) }
        catch (err) { errors.push(`${item.name}：${err instanceof Error ? err.message : '识别失败'}`) }
      }
      if (errors.length) setError(errors.join('；'))
      if (!results.length) return
      const draft = new Map<string, DraftRow>()
      const prior = rows ?? (saved?.positions.map(row => draftPosition(row, ++nextRow.current)) ?? [])
      const rowKey = (row: DraftRow) => row.symbol.trim().toUpperCase() || (row.name.trim() ? `name:${row.name.trim()}` : `draft-${row.id}`)
      prior.forEach(row => draft.set(rowKey(row), row))
      const conflicting = new Set<string>()
      for (const data of results.flatMap(result => result.rows)) {
        const detected = draftPosition(data, ++nextRow.current)
        const key = rowKey(detected)
        const existing = draft.get(key)
        if (!existing) { draft.set(key, detected); continue }
        const merged = { ...existing }
        for (const field of ['quantity', 'cost_price', 'market_price'] as const) {
          const conflictKey = `${key}/${field}`
          if (merged[field] && detected[field] && Number(merged[field]) !== Number(detected[field])) conflicting.add(conflictKey)
          merged[field] = conflicting.has(conflictKey) ? '' : merged[field] || detected[field]
        }
        draft.set(key, { ...merged, name: merged.name || detected.name })
      }
      setRows([...draft.values()])
      const priorCloses = closedRows ?? (saved?.closed_positions ?? []).map(row => draftClosedPosition(row, ++nextRow.current, true))
      const closeKey = (row: ClosedDraft) => row.symbol.trim().toUpperCase() || (row.name.trim() ? `name:${row.name.trim()}` : `draft-${row.id}`)
      const closeDraft = new Map<string, ClosedDraft>()
      priorCloses.forEach(row => closeDraft.set(closeKey(row), row))
      const detectedCloses = results.flatMap(result => result.closed_candidates ?? [])
      for (const candidate of detectedCloses) {
        const detected = draftClosedPosition(candidate, ++nextRow.current)
        const key = closeKey(detected)
        const existing = closeDraft.get(key)
        if (!existing) { closeDraft.set(key, detected); continue }
        closeDraft.set(key, {
          ...existing,
          symbol: existing.symbol || detected.symbol,
          name: existing.name || detected.name,
          daily_pnl: existing.daily_pnl !== '' ? existing.daily_pnl : detected.daily_pnl,
          daily_return_pct: existing.daily_return_pct !== '' ? existing.daily_return_pct : detected.daily_return_pct,
        })
      }
      setClosedRows([...closeDraft.values()])
      const currentSummary = summary ?? draftSummary(saved?.account_summary)
      const recognizedSummaries = results.filter(result => result.account_summary).map(result => draftSummary(result.account_summary))
      const summaryFields: (keyof SummaryDraft)[] = [
        'equity', 'market_value', 'position_pct', 'floating_pnl', 'available_cash', 'withdrawable_cash', 'daily_pnl', 'daily_return_pct',
      ]
      const recognizedValue = (field: keyof SummaryDraft) => {
        const values = [...new Set(recognizedSummaries.map(item => item[field]).filter(Boolean))]
        return { value: values.length === 1 ? values[0] : '', conflict: values.length > 1 }
      }
      const recognized = Object.fromEntries(summaryFields.map(field => [field, recognizedValue(field)])) as Record<keyof SummaryDraft, { value: string; conflict: boolean }>
      const summaryConflict = summaryFields.some(field => recognized[field].conflict)
      setSummary(Object.fromEntries(summaryFields.map(field => [field, currentSummary[field] || recognized[field].value])) as SummaryDraft)
      if (!rows) setNote(saved?.confirmation_note ?? '')
      setOcrText(results.map(result => result.text).filter(Boolean).join('\n\n'))
      const found = results.reduce((total, result) => total + result.rows.length, 0)
      const closeCount = detectedCloses.length
      const mobile = results.some(result => result.layout === 'ths_mobile')
      const warnings = [...new Set(results.flatMap(result => result.warnings ?? []))]
      if (summaryConflict) warnings.push('多张截图的账户汇总数值不一致，冲突项目已留空；请核对后填写。')
      const statusText = !found ? '没有识别到持仓行。可裁剪持仓区域后重试，或手动录入。'
        : conflicting.size ? '部分截图数据不一致，冲突字段已留空，请对照券商截图补齐。'
          : '识别完成。请逐行核对代码、股数和价格，补齐空白字段或删除误识别行。'
      setNotice([mobile ? '识别为同花顺手机持仓。股数按截图市值除以现价推算；零持仓只作当日卖出线索，不会自动确认。' : '', closeCount ? `发现 ${closeCount} 条当日卖出候选，请逐条核对并勾选。` : '', ...warnings, statusText].filter(Boolean).join(' '))
    } finally { setOcrBusy(false) }
  }

  function saveSnapshot() {
    if (busy || !confirmed || !rows) return
    const seen = new Set<string>()
    const positions: HoldingPosition[] = []
    for (const [index, row] of rows.entries()) {
      const symbol = row.symbol.trim().toUpperCase()
      const quantity = Number(row.quantity)
      if (!symbolPattern.test(symbol) || !Number.isSafeInteger(quantity) || quantity < 1 || quantity > 1e9 || seen.has(symbol)) {
        setError(`请核对第 ${index + 1} 行。证券代码需含 .SH、.SZ 或 .BJ，股数为 1 至 10 亿的整数，同一代码只保留一行。`)
        return
      }
      const cost = row.cost_price === '' ? null : Number(row.cost_price)
      const market = row.market_price === '' ? null : Number(row.market_price)
      if ((cost !== null && !Number.isFinite(cost)) || (market !== null && (!Number.isFinite(market) || market <= 0))) {
        setError(`请核对第 ${index + 1} 行的价格。`)
        return
      }
      seen.add(symbol)
      positions.push({ symbol, quantity, name: row.name.trim(), cost_price: cost, market_price: market })
    }
    const closedPositions: ClosedPosition[] = []
    const closedSeen = new Set<string>()
    for (const [index, row] of (closedRows ?? []).filter(item => item.selected).entries()) {
      const symbol = row.symbol.trim().toUpperCase()
      const dailyPnl = parseOptionalNumber(row.daily_pnl)
      const dailyReturn = parseOptionalNumber(row.daily_return_pct)
      if (!symbolPattern.test(symbol) || closedSeen.has(symbol)) {
        setError(`请核对第 ${index + 1} 条当日卖出候选。证券代码需含 .SH、.SZ 或 .BJ，且不能重复。`)
        return
      }
      if (dailyPnl === undefined || dailyReturn === undefined) {
        setError(`请核对 ${symbol} 的当日盈亏或盈亏比例。`)
        return
      }
      closedSeen.add(symbol)
      closedPositions.push({ symbol, name: row.name.trim(), daily_pnl: dailyPnl, daily_return_pct: dailyReturn })
    }
    const summaryDraft = summary ?? draftSummary()
    const equity = parseOptionalNumber(summaryDraft.equity)
    const marketValue = parseOptionalNumber(summaryDraft.market_value)
    const positionPct = parseOptionalNumber(summaryDraft.position_pct)
    const floatingPnl = parseOptionalNumber(summaryDraft.floating_pnl)
    const availableCash = parseOptionalNumber(summaryDraft.available_cash)
    const withdrawableCash = parseOptionalNumber(summaryDraft.withdrawable_cash)
    const dailyPnl = parseOptionalNumber(summaryDraft.daily_pnl)
    const dailyReturn = parseOptionalNumber(summaryDraft.daily_return_pct)
    const isNegative = (value: number | null | undefined) => value !== null && value !== undefined && value < 0
    if ([equity, marketValue, positionPct, floatingPnl, availableCash, withdrawableCash, dailyPnl, dailyReturn].some(value => value === undefined)
      || [equity, marketValue, availableCash, withdrawableCash, positionPct].some(isNegative)) {
      setError('请核对账户概要数值。总资产、持仓市值、现金和仓位不能小于 0；其余数值须为有效数字。')
      return
    }
    setError('')
    save.mutate({
      positions,
      closed_positions: closedPositions,
      account_summary: hasSummaryValue(summaryDraft) ? {
        equity, market_value: marketValue, position_pct: positionPct, floating_pnl: floatingPnl,
        available_cash: availableCash, withdrawable_cash: withdrawableCash,
        daily_pnl: dailyPnl, daily_return_pct: dailyReturn,
      } : null,
    })
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <PageHeader title="真实持仓" subtitle="收盘快照 · 净变动对比 · 每日操作复盘" right={<Link to="/trading-system" className={button}>交易体系</Link>} />
      <div className="min-h-0 flex-1 overflow-y-auto p-4 md:p-5">
        <div className="mx-auto grid max-w-[1440px] items-start gap-4 xl:grid-cols-[minmax(0,1fr)_250px]">
          <div className="min-w-0 space-y-4">
            <section className={section}>
              <div className="flex flex-wrap items-end gap-3">
                <form className="flex items-end gap-2" onSubmit={event => {
                  event.preventDefault()
                  if (!accountPattern.test(accountInput.trim()) || busy || editing) return
                  if (accountInput.trim() !== account) { clearEditor(); setAccount(accountInput.trim()) }
                }}>
                  <label className="grid gap-1 text-xs text-muted">账户标识<input list="real-holdings-accounts" className={`${input} w-36`} value={accountInput} onChange={event => setAccountInput(event.target.value)} disabled={busy || editing} maxLength={40} /></label>
                  <datalist id="real-holdings-accounts">{status.data?.accounts.map(id => <option key={id} value={id} />)}</datalist>
                  <button type="submit" className={button} disabled={busy || editing || !accountPattern.test(accountInput.trim()) || accountInput.trim() === account}>切换</button>
                </form>
                <label className="grid gap-1 text-xs text-muted">收盘日期<input type="date" className={input} value={day} max={today} disabled={busy || editing} onChange={event => switchDate(event.target.value)} /></label>
                <div className="ml-auto flex flex-wrap gap-2">
                  <input ref={file} type="file" accept=".png,.jpg,.jpeg,.webp,.bmp" multiple className="hidden" aria-label="收盘持仓截图" onChange={event => {
                    const files = Array.from(event.target.files ?? [])
                    event.target.value = ''
                    void readFiles(files)
                  }} />
                  <button type="button" className={primary} disabled={!status.data?.ocr.available || !canEdit || busy} onClick={() => file.current?.click()}>
                    <Camera className="h-3.5 w-3.5" />{ocrBusy ? '正在本机识别…' : '上传截图识别'}
                  </button>
                  {!editing && <button type="button" className={button} onClick={beginEdit} disabled={!canEdit || busy}>{saved ? '修正已确认快照' : '手动录入'}</button>}
                </div>
              </div>
              <p className="mt-3 text-xs leading-relaxed text-muted">
                当前账户 <span className="font-mono text-secondary">{account}</span>。可上传多张完整收盘持仓截图，识别在本机完成，确认后只保存结构化持仓。
                {status.data && !status.data.ocr.available && ` ${status.data.ocr.message ?? '本机 OCR 暂不可用。'}可先手动录入。`}
                {status.data && !status.data.feishu_configured && <> <Link to="/settings?tab=monitoring&highlight=webhooks" className="text-accent hover:underline">配置飞书机器人</Link>后，新快照将自动推送复盘。</>}
              </p>
              {status.isError && <p className="mt-2 text-xs text-danger" role="alert">{status.error.message}</p>}
              {detail.isPending && <p className="mt-2 text-xs text-muted">正在读取收盘快照…</p>}
              {detail.isError && <p className="mt-2 text-xs text-danger" role="alert">{detail.error.message} <button type="button" onClick={() => void detail.refetch()} className="ml-2 text-accent">重试</button></p>}
            </section>

            {editing && <section className={section} aria-labelledby="holding-editor">
              <div className="flex items-center justify-between gap-2">
                <h2 id="holding-editor" className="font-semibold text-foreground">核对收盘持仓</h2>
                <button type="button" className={button} disabled={busy} onClick={() => {
                  setConfirmed(false)
                  const id = ++nextRow.current
                  setRows([...rows, draftPosition({ symbol: '', quantity: null }, id)])
                }}><Plus className="h-3.5 w-3.5" />添加一行</button>
              </div>
              {notice && <p className="mt-2 text-xs text-warning" role="status">{notice}</p>}
              <div className="mt-3 rounded-btn border border-border p-3" aria-labelledby="account-summary-editor">
                <h3 id="account-summary-editor" className="text-sm font-medium text-foreground">账户概要</h3>
                <p className="mt-1 text-xs leading-relaxed text-muted">核对券商截图中的资产、仓位、盈亏和现金；未识别或未填写的项目保持“未提供”，不会按 0 保存。仓位按截图百分数填写，可高于 100%。</p>
                <div className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
                  {([
                    ['equity', '账户总资产（元）'], ['market_value', '总持仓市值（元）'], ['position_pct', '仓位（%，可高于 100）'],
                    ['floating_pnl', '浮动盈亏（元）'], ['available_cash', '可用资金（元）'], ['withdrawable_cash', '可取资金（元）'],
                    ['daily_pnl', '当日总盈亏（元）'], ['daily_return_pct', '当日盈亏比例（%，如 -0.3）'],
                  ] as const).map(([field, label]) => <label key={field} className="grid gap-1 text-xs text-muted">{label}
                    <input aria-label={label} type="number" step="any" min={['equity', 'market_value', 'position_pct', 'available_cash', 'withdrawable_cash'].includes(field) ? '0' : undefined} className={input} value={summary?.[field] ?? ''} disabled={busy}
                      onChange={event => { setConfirmed(false); setSummary({ ...(summary ?? draftSummary()), [field]: event.target.value }) }} />
                  </label>)}
                </div>
                {(saved?.account_summary?.return_source === 'estimated' || saved?.account_summary?.position_source === 'derived' || saved?.account_summary?.market_value_source === 'positions') && <p className="mt-2 text-[11px] leading-relaxed text-muted">上次估算的比例或持仓市值会留空；确认后按本次账户总资产、当日盈亏和完整持仓重新计算。</p>}
              </div>
              {rows.length ? <div className="mt-3 overflow-x-auto rounded-btn border border-border">
                <table className="w-full min-w-[35rem] text-left text-xs">
                  <thead className="bg-elevated text-muted"><tr><th className="px-2 py-2">证券代码</th><th className="px-2 py-2">名称</th><th className="px-2 py-2">持仓股数</th><th className="px-2 py-2">成本价（选填）</th><th className="px-2 py-2">截图现价（选填）</th><th aria-label="移除" /></tr></thead>
                  <tbody>{rows.map((row, index) => <tr key={row.id} className="border-t border-border">
                    {(['symbol', 'name', 'quantity', 'cost_price', 'market_price'] as const).map((field, col) => <td key={field} className="px-2 py-1.5">
                      <input aria-label={`第 ${index + 1} 行 ${['证券代码', '名称', '持仓股数', '成本价', '截图现价'][col]}`} value={row[field]}
                        type={col > 1 ? 'number' : 'text'} min={col === 2 || col === 4 ? 0 : undefined} step={col === 2 ? 1 : 'any'} maxLength={col === 0 ? 10 : col === 1 ? 80 : undefined} disabled={busy}
                        placeholder={field === 'symbol' ? '600000.SH' : undefined} className={`${input} w-full min-w-[5rem] text-xs ${field === 'name' ? '' : 'font-mono'}`} onChange={event => {
                          setConfirmed(false)
                          setRows(rows.map(item => item.id === row.id ? { ...item, [field]: event.target.value } : item))
                        }} />
                    </td>)}
                    <td className="px-2"><button type="button" disabled={busy} aria-label={`移除第 ${index + 1} 行`} className="p-1 text-muted hover:text-danger" onClick={() => {
                      setRows(rows.filter(item => item.id !== row.id)); setConfirmed(false)
                    }}><Trash2 className="h-4 w-4" /></button></td>
                  </tr>)}</tbody>
                </table>
              </div> : <p className="mt-3 rounded-btn bg-elevated p-3 text-xs text-muted">当前无持仓行。账户空仓时可直接确认，仍有持仓时请添加或上传截图。</p>}
              <div className="mt-3 rounded-btn border border-border p-3" aria-labelledby="closed-candidates-heading">
                <h3 id="closed-candidates-heading" className="text-sm font-medium text-foreground">当日卖出候选（可选）</h3>
                <p className="mt-1 text-xs leading-relaxed text-warning">截图中的零持仓只提供线索。请逐条勾选确实在当日卖出的证券，并核对代码；该记录不包含准确卖出股数、成交价格或时间。</p>
                {closedRows?.length ? <ul className="mt-3 space-y-3">{closedRows.map((row, index) => <li key={row.id} className="rounded-btn bg-elevated p-3">
                  <label className="flex items-start gap-2 text-xs text-secondary">
                    <input type="checkbox" aria-label={`确认第 ${index + 1} 条为当日已卖出`} className="mt-0.5 accent-accent" checked={row.selected} disabled={busy}
                      onChange={event => { setConfirmed(false); setClosedRows(closedRows.map(item => item.id === row.id ? { ...item, selected: event.target.checked } : item)) }} />
                    <span>确认这是该账户当日已卖出的证券</span>
                  </label>
                  <div className="mt-2 grid gap-2 sm:grid-cols-2">
                    <label className="grid gap-1 text-xs text-muted">第 {index + 1} 条卖出候选证券代码
                      <input aria-label={`第 ${index + 1} 条卖出候选证券代码`} type="text" maxLength={10} placeholder="600000.SH" className={`${input} font-mono`} value={row.symbol} disabled={busy}
                        onChange={event => { setConfirmed(false); setClosedRows(closedRows.map(item => item.id === row.id ? { ...item, symbol: event.target.value } : item)) }} />
                    </label>
                    <label className="grid gap-1 text-xs text-muted">第 {index + 1} 条卖出候选名称
                      <input aria-label={`第 ${index + 1} 条卖出候选名称`} type="text" maxLength={80} className={input} value={row.name} disabled={busy}
                        onChange={event => { setConfirmed(false); setClosedRows(closedRows.map(item => item.id === row.id ? { ...item, name: event.target.value } : item)) }} />
                    </label>
                    <label className="grid gap-1 text-xs text-muted">当日盈亏（元，选填）
                      <input aria-label={`第 ${index + 1} 条卖出候选当日盈亏`} type="number" step="any" className={input} value={row.daily_pnl} disabled={busy}
                        onChange={event => { setConfirmed(false); setClosedRows(closedRows.map(item => item.id === row.id ? { ...item, daily_pnl: event.target.value } : item)) }} />
                    </label>
                    <label className="grid gap-1 text-xs text-muted">当日盈亏比例（%，选填）
                      <input aria-label={`第 ${index + 1} 条卖出候选盈亏比例`} type="number" step="any" className={input} value={row.daily_return_pct} disabled={busy}
                        onChange={event => { setConfirmed(false); setClosedRows(closedRows.map(item => item.id === row.id ? { ...item, daily_return_pct: event.target.value } : item)) }} />
                    </label>
                  </div>
                </li>)}</ul> : <p className="mt-2 text-xs text-muted">暂无识别到的零持仓卖出候选。可以只确认持仓和账户盈亏。</p>}
              </div>
              {ocrText && <details className="mt-3 text-xs text-muted"><summary className="cursor-pointer">对照 OCR 原文</summary><pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap rounded-btn bg-base p-2 text-xs">{ocrText}</pre></details>}
              <label className="mt-3 grid gap-1 text-xs text-muted">交易计划与操作原因（选填，仅本地显示）
                <textarea className={`${input} min-h-16 text-xs`} value={note} onChange={event => setNote(event.target.value)} maxLength={500} disabled={busy} placeholder="记录操作是否符合计划，以及截图中看不到的买卖原因。" />
              </label>
              <label className="mt-3 flex items-start gap-2 text-xs leading-relaxed text-secondary">
                <input type="checkbox" className="mt-0.5 accent-accent" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} disabled={busy} />
                {rows.length ? '我已逐行核对，这是该账户当日的完整收盘持仓。' : '确认该账户当日收盘已经空仓。'}
              </label>
              {saved && <p className="mt-2 text-xs text-muted">同日修正会更新复盘。若已安排过推送，修正仅保存在本地。</p>}
              <div className="mt-3 flex flex-wrap justify-end gap-2 border-t border-border pt-3">
                <button type="button" className={button} disabled={busy} onClick={clearEditor}>取消编辑</button>
                <button type="button" className={primary} disabled={!confirmed || busy} onClick={saveSnapshot}><ClipboardCheck className="h-3.5 w-3.5" />{save.isPending ? '正在保存…' : '确认持仓并生成复盘'}</button>
              </div>
            </section>}
            {error && <p className="rounded-btn border border-danger/30 p-3 text-xs text-danger" role="alert">{error}</p>}

            {saved && <section className={section} aria-labelledby="confirmed-holdings">
              <h2 id="confirmed-holdings" className="font-semibold text-foreground">已确认持仓 <span className="ml-1 font-mono text-xs font-normal text-muted">{saved.snapshot_date} · {saved.positions.length} 只</span></h2>
              {saved.positions.length ? <div className="mt-3 overflow-x-auto"><table className="w-full min-w-[24rem] text-xs">
                <thead className="border-b border-border text-muted"><tr><th className="py-2 text-left">证券</th><th className="py-2 text-right">股数</th><th className="py-2 text-right">成本价</th><th className="py-2 text-right">截图现价</th><th className="py-2 text-right">点评</th></tr></thead>
                <tbody>{saved.positions.map(row => <tr key={row.symbol} className="border-b border-border/50 last:border-none">
                  <th scope="row" className="py-2 text-left font-medium text-foreground">{row.name} <span className="font-mono text-muted">{row.symbol}</span></th>
                  <td className="py-2 text-right font-mono">{formatShares(row.quantity)}</td><td className="py-2 text-right font-mono">{row.cost_price ?? '—'}</td><td className="py-2 text-right font-mono">{row.market_price ?? '—'}</td>
                  <td className="py-2 text-right"><Link to={`/investment-review?symbol=${encodeURIComponent(row.symbol)}`} aria-label={`点评 ${row.name || row.symbol}`} className="whitespace-nowrap text-accent hover:underline">查看点评</Link></td>
                </tr>)}</tbody>
              </table></div> : <p className="mt-2 text-xs text-muted">已确认空仓。</p>}
              {saved.confirmation_note && <p className="mt-3 whitespace-pre-wrap rounded-btn bg-elevated p-2.5 text-xs leading-relaxed text-secondary">{saved.confirmation_note}</p>}
            </section>}
            {detail.data && <Review detail={detail.data} />}
          </div>

          <aside className={section} aria-label="收盘持仓历史">
            <h2 className="flex items-center gap-1.5 text-sm font-semibold text-foreground"><History className="h-3.5 w-3.5 text-muted" />快照历史</h2>
            {history.isPending && <p className="mt-3 text-xs text-muted">正在加载历史…</p>}
            {history.isError && <p className="mt-3 text-xs text-danger" role="alert">{history.error.message}</p>}
            {history.data?.snapshots.length === 0 && <p className="mt-3 text-xs text-muted">该账户暂无已确认快照。</p>}
            <ul className="mt-2 max-h-96 space-y-1 overflow-auto">
              {history.data?.snapshots.map(item => <li key={item.snapshot_date}>
                <button type="button" disabled={busy || editing} aria-current={item.snapshot_date === day ? 'date' : undefined}
                  onClick={() => switchDate(item.snapshot_date)} className={`flex w-full items-center justify-between gap-2 rounded-btn px-2 py-2 text-left text-xs disabled:opacity-60 ${item.snapshot_date === day ? 'bg-accent/15 text-accent' : 'text-secondary hover:bg-elevated'}`}>
                  <span className="font-mono">{item.snapshot_date}</span><span>{item.position_count} 只</span>
                </button>
              </li>)}
            </ul>
            <p className="mt-3 border-t border-border pt-3 text-xs leading-relaxed text-muted">同一账户按日期对比。仅凭两张持仓快照，无法还原成交价、成交时点或日内往返交易。</p>
          </aside>
        </div>
      </div>
    </div>
  )
}
