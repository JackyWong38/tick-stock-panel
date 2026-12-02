import { openStockPreview, type StockPreviewTradePoint } from '@/extensions/stockPreview'
import type { PaperExecutionTimeKind, PaperFill, PaperOrder, PaperRound, PaperTradeReason } from '@/lib/api'
import { cnDateTimeFromUtc } from '@/lib/format'

const EXECUTION_TIME_LABEL: Record<PaperExecutionTimeKind, string> = {
  intraday: '盘中撮合',
  open: '按开盘价撮合',
  close: '按收盘价撮合',
  unknown: '成交时刻未记录',
}

export function tradeReasonText(reason: PaperTradeReason | null | undefined): string {
  if (!reason) return '原因未记录'
  const signals = reason.signal_labels?.length ? reason.signal_labels : reason.signals
  return [...new Set([reason.label, reason.strategy_name, reason.rule_name, reason.detail, ...(signals ?? [])]
    .map(value => value?.trim()).filter(Boolean))].join(' · ') || '原因未记录'
}

function executionPoint(
  id: string,
  side: 'buy' | 'sell',
  date: string | null | undefined,
  price: number | null | undefined,
  executionAt: string | null | undefined,
  timeKind: PaperExecutionTimeKind | undefined,
  reason: PaperTradeReason | null | undefined,
  bookedAt?: string | null,
): StockPreviewTradePoint | null {
  const stamp = cnDateTimeFromUtc(executionAt)
  const executionDate = date || stamp.slice(0, 10)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(executionDate) || price == null || !Number.isFinite(price) || price <= 0) return null
  // Matching and booking can land on different dates. Use only a market timestamp on this row's session.
  const time = timeKind && timeKind !== 'unknown' && stamp.startsWith(`${executionDate} `) ? stamp.slice(11) : null
  const recorded = time ? '' : cnDateTimeFromUtc(bookedAt)
  return {
    id, side, date: executionDate, time, price,
    reason: tradeReasonText(reason),
    timeLabel: EXECUTION_TIME_LABEL[time && timeKind ? timeKind : 'unknown'],
    ...(recorded.startsWith(`${executionDate} `) ? { recordedTime: recorded.slice(11) } : {}),
  }
}

export function fillPoint(fill: PaperFill): StockPreviewTradePoint | null {
  if (fill.side === 'corp_action' || fill.kind === 'corp_action') return null
  return executionPoint(
    fill.order_id || String(fill.seq), fill.side, fill.date, fill.price,
    fill.execution_at, fill.execution_time_kind, fill.trade_reason, fill.booked_at ?? fill.ts,
  )
}

export function orderPoint(order: PaperOrder, fill?: PaperFill): StockPreviewTradePoint | null {
  if (order.status !== 'filled') return null
  return executionPoint(
    order.id, order.side, order.execution_date ?? fill?.date, order.fill_price ?? fill?.price,
    order.execution_at ?? fill?.execution_at, order.execution_time_kind ?? fill?.execution_time_kind,
    order.trade_reason ?? fill?.trade_reason, fill?.booked_at ?? fill?.ts ?? order.filled_at,
  )
}

export function roundPoints(round: PaperRound, fillsByOrder: ReadonlyMap<string, PaperFill>) {
  const buy = round.entry_order_id ? fillsByOrder.get(round.entry_order_id) : undefined
  const sell = round.exit_order_id ? fillsByOrder.get(round.exit_order_id) : undefined
  return {
    buy: executionPoint(
      round.entry_order_id || `buy-${round.symbol}-${round.open_date}`,
      'buy', round.open_date, round.entry_price ?? buy?.price,
      round.entry_execution_at ?? buy?.execution_at, round.entry_execution_time_kind ?? buy?.execution_time_kind,
      round.entry_trade_reason ?? buy?.trade_reason, buy?.booked_at ?? buy?.ts,
    ),
    sell: executionPoint(
      round.exit_order_id || `sell-${round.symbol}-${round.close_date}`,
      'sell', round.close_date, round.exit_price ?? sell?.price,
      round.exit_execution_at ?? sell?.execution_at, round.exit_execution_time_kind ?? sell?.execution_time_kind,
      round.exit_trade_reason ?? sell?.trade_reason, sell?.booked_at ?? sell?.ts,
    ),
  }
}

export function PaperStockButton({ symbol, name, points = [] }: {
  symbol: string
  name?: string
  points?: readonly (StockPreviewTradePoint | null)[]
}) {
  const validPoints = points.filter((point): point is StockPreviewTradePoint => point !== null)
  return (
    <button
      type="button"
      aria-label={`打开 ${name || symbol} 股票详情`}
      title="打开股票详情"
      onClick={() => openStockPreview({ symbol, name, ...(validPoints.length ? { tradePoints: validPoints } : {}) })}
      className="inline-flex max-w-full min-w-0 flex-wrap items-baseline gap-x-1.5 rounded text-left text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
    >
      <span className="font-mono tabular-nums">{symbol}</span>
      {name && <span className="break-words font-sans text-[11px] text-secondary">{name}</span>}
    </button>
  )
}

export function PaperExecutionLine({ point, fallbackDate, fallbackReason }: {
  point: StockPreviewTradePoint | null
  fallbackDate?: string
  fallbackReason?: PaperTradeReason | null
}) {
  const date = point?.date || fallbackDate
  const reason = point?.reason || tradeReasonText(fallbackReason)
  return (
    <div className="min-w-0 space-y-0.5 text-left">
      <div className="flex flex-wrap items-baseline gap-x-1.5 font-mono text-[11px] tabular-nums">
        {date && <span className="text-secondary">{date}{point?.time ? ` ${point.time}` : ''}</span>}
        {point && <span className="font-medium text-foreground">@ {point.price.toFixed(4)}</span>}
        {!point?.time && <span className="font-sans text-muted">成交时刻未记录</span>}
        {point?.time && point.timeLabel && <span className="font-sans text-muted">{point.timeLabel}</span>}
        {point?.recordedTime && <span className="font-sans text-muted">记账 {point.recordedTime}</span>}
      </div>
      <p className="break-words font-sans text-[11px] text-secondary">{reason}</p>
    </div>
  )
}
