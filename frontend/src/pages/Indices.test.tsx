// @vitest-environment jsdom
import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Etfs, Indices } from './Indices'

type MinuteResponse = {
  symbol: string
  date: string
  rows: { datetime: string; close: number }[]
}
const fixtures = vi.hoisted(() => ({
  pending: [] as { symbol: string; day: string; resolve: (value: MinuteResponse) => void; reject: (error: Error) => void }[],
  quotes: [] as string[][],
  mounts: 0,
}))

vi.mock('@/lib/api', () => ({
  api: {
    syncIndexDaily: async () => ({ status: 'partial', index_count: 32, rows_written: 120,
      coverage: { status: 'partial', requested: 32, received: 30, missing_symbol_days: 12, earliest_gap: '2026-09-08' } }),
    marketCatalog: async (assetType: string) => ({
      complete: true,
      rows: assetType === 'etf' ? [
        { symbol: '510300.SH', name: '沪深300ETF', exchange: 'SH', categories: [], source: 'fuyao' },
        { symbol: '159915.SZ', name: '创业板ETF', exchange: 'SZ', categories: [], source: 'fuyao' },
      ] : [
        { symbol: '000004.SH', name: '工业指数', exchange: 'SH', categories: [], source: 'fuyao' },
        ...Array.from({ length: 31 }, (_, index) => ({
          symbol: `${880000 + index}.TI`, name: `概念指数 ${index}`, exchange: 'TI', categories: ['cn_concept'], source: 'fuyao',
        })),
      ],
    }),
    indexCatalogQuotes: async (symbols: string[]) => {
      fixtures.quotes.push(symbols)
      return { rows: symbols.map(symbol => ({ symbol, last_price: 188.12, change_pct: 3.21 })) }
    },
    indexDaily: async (symbol: string) => ({
      symbol,
      rows: ['2026-09-09', '2026-09-10', '2026-09-11'].map(date => ({
        date, open: 10, high: 12, low: 9, close: 11, volume: 1,
      })),
    }),
    indexMinute: (symbol: string, day: string) => new Promise<MinuteResponse>((resolve, reject) => {
      fixtures.pending.push({ symbol, day, resolve, reject })
    }),
  },
}))
vi.mock('@/lib/useSharedQueries', () => ({
  useCapabilities: () => ({ data: { capabilities: { 'kline.minute.batch': true } } }),
}))
vi.mock('@/components/charts/LightweightDaily', () => ({
  LightweightDaily: ({ data, onDateClick }: {
    data: { date: string }[]; onDateClick: (date: string) => void
  }) => <div>{data.map(row => (
    <button key={row.date} data-day={row.date} onClick={() => onDateClick(row.date)}>{row.date}</button>
  ))}</div>,
}))
vi.mock('@/components/charts/LightweightIntraday', () => ({
  LightweightIntraday: ({ data, date }: { data: MinuteResponse['rows']; date: string }) => {
    const [mount] = useState(() => ++fixtures.mounts)
    return <div data-chart data-mount={mount}>{`${date}|${data[0].datetime}|${data[0].close}`}</div>
  },
}))

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  fixtures.pending.length = 0
  fixtures.quotes.length = 0
  fixtures.mounts = 0
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: {
    retry: false, staleTime: Infinity, gcTime: Infinity,
  } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
})

// React Query batches observer notifications on the next timer tick.
async function settle() {
  for (let i = 0; i < 5; i++) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
  }
}

async function resolveDay(day: string, close: number) {
  const index = fixtures.pending.findIndex(call => call.day === day)
  expect(index).toBeGreaterThanOrEqual(0)
  const [call] = fixtures.pending.splice(index, 1)
  await act(async () => call.resolve({
    symbol: call.symbol, date: day, rows: [{ datetime: `${day}T09:35:00`, close }],
  }))
  await settle()
}

async function clickDay(day: string) {
  const button = host.querySelector<HTMLButtonElement>(`[data-day="${day}"]`)
  expect(button).not.toBeNull()
  await act(async () => button!.click())
  await settle()
}

it('shows partial index history coverage after syncing', async () => {
  await act(async () => root.render(
    <MemoryRouter><QueryClientProvider client={client}><Indices /></QueryClientProvider></MemoryRouter>,
  ))
  await settle()
  const button = [...host.querySelectorAll('button')].find(item => item.textContent?.includes('同步指数日K'))
  expect(button).toBeDefined()
  await act(async () => button!.click())
  await settle()
  expect(host.textContent).toContain('部分指数日K仍有缺口')
  expect(host.textContent).toContain('缺失 12 个标的交易日')
  expect(host.textContent).toContain('2026-09-08')
})

it('keeps selected dates isolated across delayed, out-of-order and cached responses', async () => {
  await act(async () => root.render(
    <MemoryRouter><QueryClientProvider client={client}><Indices /></QueryClientProvider></MemoryRouter>,
  ))
  await settle()
  const chart = () => host.querySelector<HTMLElement>('[data-chart]')
  await resolveDay('2026-09-11', 11)
  expect(chart()?.textContent).toBe('2026-09-11|2026-09-11T09:35:00|11')

  await clickDay('2026-09-10')
  expect(chart()).toBeNull()
  await clickDay('2026-09-09')
  await resolveDay('2026-09-10', 10)
  expect(chart()).toBeNull()
  await resolveDay('2026-09-09', 9)
  expect(chart()?.textContent).toBe('2026-09-09|2026-09-09T09:35:00|9')

  const mount9 = chart()?.dataset.mount
  await clickDay('2026-09-11')
  expect(chart()?.textContent).toBe('2026-09-11|2026-09-11T09:35:00|11')
  expect(chart()?.dataset.mount).not.toBe(mount9)

  const mount11 = chart()?.dataset.mount
  await act(async () => { void client.invalidateQueries({ queryKey: ['index-minute'] }) })
  await settle()
  expect(chart()?.textContent).toBe('2026-09-11|2026-09-11T09:35:00|11')
  await resolveDay('2026-09-11', 12)
  expect(chart()?.textContent).toBe('2026-09-11|2026-09-11T09:35:00|12')
  expect(chart()?.dataset.mount).toBe(mount11)
})

it('filters the ETF directory without filtering the current chart', async () => {
  await act(async () => root.render(
    <MemoryRouter><QueryClientProvider client={client}><Etfs /></QueryClientProvider></MemoryRouter>,
  ))
  await settle()
  const list = host.querySelector('aside')!
  const filter = list.querySelector('select')!
  expect(list.textContent).toContain('510300.SH')
  expect(list.textContent).toContain('159915.SZ')

  await act(async () => {
    filter.value = 'SZ'
    filter.dispatchEvent(new Event('change', { bubbles: true }))
  })
  expect(list.textContent).not.toContain('510300.SH')
  expect(host.querySelector('section h2')?.textContent).toBe('沪深300ETF')

  const target = Array.from(list.querySelectorAll('button')).find(button => button.textContent?.includes('159915.SZ'))
  await act(async () => target!.click())
  await settle()
  expect(host.querySelector('section h2')?.textContent).toBe('创业板ETF')
})

it('shows a minute-source error inline and retries the selected chart without clearing daily data', async () => {
  await act(async () => root.render(
    <MemoryRouter><QueryClientProvider client={client}><Indices /></QueryClientProvider></MemoryRouter>,
  ))
  await settle()
  const fail = async () => {
    const call = fixtures.pending.shift()!
    await act(async () => call.reject(new Error('新浪财经 连接失败（RemoteProtocolError）')))
    await settle()
  }
  const alert = () => host.querySelector<HTMLElement>('[role="alert"]')
  const chart = () => host.querySelector<HTMLElement>('[data-chart]')

  await fail()
  expect(alert()?.textContent).toContain('新浪财经 连接失败')
  expect(host.textContent).not.toContain('暂无分时数据')
  expect(host.querySelector('[data-day="2026-09-11"]')).not.toBeNull()
  await act(async () => alert()!.querySelector('button')!.click())
  await settle()
  await resolveDay('2026-09-11', 11)
  expect(alert()).toBeNull()
  expect(chart()?.textContent).toBe('2026-09-11|2026-09-11T09:35:00|11')

  await act(async () => { void client.invalidateQueries({ queryKey: ['index-minute'] }) })
  await settle()
  await fail()
  expect(alert()?.textContent).toContain('当前显示上次加载的数据')
  expect(chart()?.textContent).toBe('2026-09-11|2026-09-11T09:35:00|11')
})

it('requests visible index quotes again when paging and filtering the catalog', async () => {
  await act(async () => root.render(
    <MemoryRouter><QueryClientProvider client={client}><Indices /></QueryClientProvider></MemoryRouter>,
  ))
  await settle()
  const list = host.querySelector('aside')!
  const indexRow = (symbol: string) => [...list.querySelectorAll('button')].find(button => button.textContent?.includes(symbol))
  expect(indexRow('000004.SH')?.textContent).toContain('3.21%')
  expect(fixtures.quotes.at(-1)).toHaveLength(30)
  await act(async () => list.querySelector<HTMLButtonElement>('[aria-label="下一页"]')!.click())
  await settle()
  expect(indexRow('880030.TI')?.textContent).toContain('188.12')
  expect(fixtures.quotes.at(-1)).toContain('880030.TI')

  const filter = list.querySelector('select')!
  await act(async () => {
    filter.value = 'exchange'
    filter.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await settle()
  expect(fixtures.quotes.at(-1)).toContain('000004.SH')
  expect(fixtures.quotes.at(-1)).not.toContain('880030.TI')
  expect(indexRow('000004.SH')?.textContent).toContain('3.21%')

  await act(async () => {
    filter.value = 'all'
    filter.dispatchEvent(new Event('change', { bubbles: true }))
    const search = list.querySelector('input')!
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(search, '880030')
    search.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await settle()
  expect(fixtures.quotes.at(-1)).toEqual(['000001.SH', '880030.TI'])
  expect(indexRow('880030.TI')?.textContent).toContain('3.21%')
})
