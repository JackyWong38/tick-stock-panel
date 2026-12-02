import type { StockPreviewTradePoint } from '@/extensions/stockPreview'
import type { MinuteKlineSession } from '@/lib/api'
import { formatMinuteTime, FULL_DAY_TIMES } from '@/lib/intraday-chart'

export interface StockPreviewTradeMarker extends StockPreviewTradePoint {
  /** Minute bucket derived only from the confirmed HH:mm:ss time. */
  bucket: string
  /** The 09:30 opening interval is represented by the first 09:31-labeled bar. */
  bucketFallback?: 'opening-minute'
}

/** Plot verified session times in the chart's adjusted price basis. */
export function matchStockPreviewTrades(
  points: readonly StockPreviewTradePoint[],
  session: MinuteKlineSession | undefined,
  adjustmentRatio: number | null,
): { markers: StockPreviewTradeMarker[]; unplotted: StockPreviewTradePoint[] } {
  if (!session || adjustmentRatio == null || !Number.isFinite(adjustmentRatio) || adjustmentRatio <= 0) {
    return { markers: [], unplotted: [...points] }
  }
  const availableBuckets = new Set(session.rows.flatMap(row => {
    if (row.datetime.slice(0, 10) !== session.date || !Number.isFinite(row.close) || row.close <= 0) return []
    const bucket = formatMinuteTime(row.datetime)
    return FULL_DAY_TIMES.includes(bucket) ? [bucket] : []
  }))
  const firstAvailableBucket = FULL_DAY_TIMES.find(bucket => availableBuckets.has(bucket))
  const markers: StockPreviewTradeMarker[] = []
  const unplotted: StockPreviewTradePoint[] = []
  for (const point of points) {
    if (point.date !== session.date || !point.time) {
      unplotted.push(point)
      continue
    }
    const bucket = point.time.slice(0, 5)
    if (availableBuckets.has(bucket)) {
      markers.push({ ...point, bucket, price: point.price * adjustmentRatio })
      continue
    }
    // Some feeds label the first 09:30–09:31 opening bar as 09:31. Only use it
    // for an exact 09:30:00 open fill, and only when it is the first observed bar.
    if (point.time === '09:30:00' && firstAvailableBucket === '09:31') {
      markers.push({ ...point, bucket: '09:31', bucketFallback: 'opening-minute', price: point.price * adjustmentRatio })
      continue
    }
    unplotted.push(point)
  }
  return { markers, unplotted }
}
