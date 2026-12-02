import type { OpenStockPreviewOptions, StockPreviewItem, StockPreviewTradePoint, StockPreviewUi } from '@/extensions/stockPreview'
import { uniqueBy, navItemKey, type NavItem } from './listNav'

interface StockPreviewRequest {
  symbol: string
  name?: string
  navList?: NavItem[]
  tradePoints?: StockPreviewTradePoint[]
}

let request: StockPreviewRequest | null = null
const listeners = new Set<() => void>()

function normalizeItem(value: unknown): NavItem | null {
  if (!value || typeof value !== 'object') return null
  const item = value as Partial<StockPreviewItem>
  if (typeof item.symbol !== 'string') return null
  const symbol = item.symbol.trim().toUpperCase()
  if (!/^\d{6}\.(SH|SZ|BJ)$/.test(symbol)) return null
  return { symbol, name: typeof item.name === 'string' ? item.name.trim() || undefined : undefined }
}

function normalizeTradePoints(value: unknown): StockPreviewTradePoint[] | undefined {
  if (value == null) return undefined
  if (!Array.isArray(value)) return undefined
  return value.flatMap((candidate: unknown) => {
    if (!candidate || typeof candidate !== 'object') return []
    const point = candidate as Partial<StockPreviewTradePoint>
    if (typeof point.id !== 'string' || !point.id.trim()
      || (point.side !== 'buy' && point.side !== 'sell')
      || typeof point.date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(point.date)
      || typeof point.price !== 'number' || !Number.isFinite(point.price) || point.price <= 0) return []
    const time = typeof point.time === 'string' && /^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(point.time) ? point.time : null
    const recordedTime = typeof point.recordedTime === 'string'
      && /^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(point.recordedTime) ? point.recordedTime : null
    return [{
      id: point.id.trim(),
      side: point.side,
      date: point.date,
      time,
      recordedTime,
      price: point.price,
      reason: typeof point.reason === 'string' ? point.reason : point.reason === null ? null : undefined,
      timeLabel: typeof point.timeLabel === 'string' ? point.timeLabel : point.timeLabel === null ? null : undefined,
    }]
  })
}

function open(options: OpenStockPreviewOptions): boolean {
  const item = normalizeItem(options)
  if (!item || (options.navList != null && !Array.isArray(options.navList))
    || (options.tradePoints != null && !Array.isArray(options.tradePoints))) return false
  const navList = options.navList ? uniqueBy(options.navList.flatMap(value => {
    const normalized = normalizeItem(value)
    return normalized ? [normalized] : []
  }), navItemKey) : undefined
  request = {
    ...item,
    name: item.name ?? navList?.find(row => row.symbol === item.symbol)?.name,
    navList,
    tradePoints: normalizeTradePoints(options.tradePoints),
  }
  listeners.forEach(listener => listener())
  return true
}

function close(): void {
  if (!request) return
  request = null
  listeners.forEach(listener => listener())
}

/** 仅由宿主安装到能力桥，不随源码扩展的独立编译产物复制状态。 */
export const stockPreviewUi: StockPreviewUi = { openStockPreview: open, closeStockPreview: close }

export function getStockPreviewRequest() { return request }

export function subscribeStockPreview(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function navigateStockPreview(symbol: string, name?: string): void {
  const item = normalizeItem({ symbol, name })
  if (!request || !item) return
  request = { ...request, ...item, tradePoints: undefined }
  listeners.forEach(listener => listener())
}
