import { expect, it } from 'vitest'
import type { StockPreviewTradePoint } from '@/extensions/stockPreview'
import type { MinuteKlineSession } from '@/lib/api'
import { matchStockPreviewTrades } from './stock-preview-trades'

const date = '2026-12-02'
const trade: StockPreviewTradePoint = { id: 'buy', date, side: 'buy', time: '09:31:33', price: 7.7239 }
const session: MinuteKlineSession = {
  date,
  prev_close: null,
  rows: [
    { datetime: `${date}T09:31:00`, open: 7.7, high: 7.73, low: 7.69, close: 7.73, volume: 50, amount: null },
    { datetime: `${date}T09:33:00`, open: 7.72, high: 7.73, low: 7.71, close: 7.72, volume: 50, amount: null },
  ],
}

it('plots the actual trade price projected to the adjusted coordinate at the verified minute', () => {
  const result = matchStockPreviewTrades([trade], session, 0.8)
  expect(result.unplotted).toHaveLength(0)
  expect(result.markers[0]).toMatchObject({ bucket: '09:31', time: '09:31:33', price: 7.7239 * 0.8 })
  expect(trade.price).toBe(7.7239)
})

it('does not move a missing, unknown or different-day execution to a nearby bar', () => {
  const wrongDay = { ...trade, date: '2026-12-03' }
  const missingMinute = { ...trade, time: '09:32:17' }
  const booked = { ...trade, time: null, recordedTime: '09:31:33' }
  const points = [wrongDay, missingMinute, booked]
  expect(matchStockPreviewTrades(points, session, 1)).toEqual({ markers: [], unplotted: points })
  expect(matchStockPreviewTrades([trade], session, null)).toEqual({ markers: [], unplotted: [trade] })
})

it('uses a 09:31-labeled opening bucket only for a 09:30 opening execution', () => {
  const open = { ...trade, time: '09:30:00' }
  const intraday = { ...trade, time: '09:30:15' }
  const result = matchStockPreviewTrades([open, intraday], session, 1)
  expect(result.markers[0]).toMatchObject({ bucket: '09:31', bucketFallback: 'opening-minute' })
  expect(result.unplotted).toEqual([intraday])
})
