// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { openStockPreview } from '@/extensions/stockPreview'
import { DashboardHoldings } from './DashboardHoldings'
import { api } from '@/lib/api'
import type { LatestHoldingsAccount } from './types'

vi.mock('@/lib/api', () => ({ api: { realHoldingsLatest: vi.fn() } }))
vi.mock('@/lib/queryKeys', () => ({ QK: { realHoldingsLatest: ['real-holdings', 'latest'] } }))
vi.mock('@/extensions/stockPreview', () => ({ openStockPreview: vi.fn(() => true) }))

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.useFakeTimers()
  vi.clearAllMocks()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
  vi.useRealTimers()
})

const account: LatestHoldingsAccount = {
  account_id: 'main', snapshot_date: '2026-12-04', position_count: 3,
  account_summary: {
    equity: 100_000, market_value: 35_500, position_pct: 35.5, floating_pnl: -800,
    available_cash: 0, withdrawable_cash: null, daily_pnl: 0, daily_return_pct: null,
    return_source: 'estimated', position_source: 'derived', market_value_source: 'positions',
  },
  positions: [
    { symbol: '000001.SZ', name: '平安银行', quantity: 100, market_price: 10 },
    { symbol: '600000.SH', name: '浦发银行', quantity: 200, market_price: 12 },
    { symbol: '600001.SH', name: '未知现价', quantity: 100, market_price: null },
  ],
}

async function render() {
  await act(async () => root.render(
    <MemoryRouter><QueryClientProvider client={client}><DashboardHoldings /></QueryClientProvider></MemoryRouter>,
  ))
  await act(async () => { await vi.advanceTimersByTimeAsync(1) })
}

it('shows the latest confirmed account summary and separates estimated values from missing values', async () => {
  vi.mocked(api.realHoldingsLatest).mockResolvedValue({ accounts: [account] })
  await render()

  expect(host.textContent).toContain('最近已确认快照')
  expect(host.textContent).toContain('最新已确认 2026-12-04')
  expect(host.textContent).toContain('¥100,000.00')
  expect(host.textContent).toContain('¥35,500.00')
  expect(host.textContent).toContain('35.50%')
  expect(host.textContent).toContain('−¥800.00')
  expect(host.textContent).toContain('按持仓现价汇总')
  expect(host.textContent).toContain('按总资产和市值估算')
  expect(host.textContent).toContain('按总资产估算')
  expect(host.textContent).toContain('当日盈亏比例')
  expect(host.textContent).toContain('未提供')
  expect(host.textContent).toContain('¥0.00')
  const positionLink = host.querySelector<HTMLAnchorElement>('a[href="/investment-review?symbol=600000.SH"]')
  expect(positionLink).not.toBeNull()
  const click = new MouseEvent('click', { bubbles: true, cancelable: true })
  positionLink!.dispatchEvent(click)
  expect(click.defaultPrevented).toBe(true)
  expect(openStockPreview).toHaveBeenCalledWith({ symbol: '600000.SH', name: '浦发银行' })
  const renderedText = host.textContent ?? ''
  expect(renderedText.indexOf('浦发银行')).toBeLessThan(renderedText.indexOf('平安银行'))
})

it('lets the user choose another account and does not invent a snapshot when none is confirmed', async () => {
  vi.mocked(api.realHoldingsLatest).mockResolvedValue({ accounts: [account, { ...account, account_id: 'secondary', snapshot_date: '2026-12-03' }] })
  await render()
  const select = host.querySelector<HTMLSelectElement>('select[aria-label="选择真实持仓账户"]')
  expect(select).not.toBeNull()
  await act(async () => {
    select!.value = 'secondary'
    select!.dispatchEvent(new Event('change', { bubbles: true }))
  })
  expect(host.textContent).toContain('secondary')
  expect(host.textContent).toContain('2026-12-03')

  client.clear()
  vi.mocked(api.realHoldingsLatest).mockResolvedValue({ accounts: [] })
  await act(async () => root.render(
    <MemoryRouter><QueryClientProvider client={client}><DashboardHoldings /></QueryClientProvider></MemoryRouter>,
  ))
  await act(async () => { await vi.advanceTimersByTimeAsync(1) })
  expect(host.textContent).toContain('暂无已确认的真实持仓快照')
  expect(host.querySelector('a[href="/real-holdings"]')).not.toBeNull()
})

it('keeps permission and service error details out of the dashboard', async () => {
  vi.mocked(api.realHoldingsLatest).mockRejectedValue(new Error('403 account=secret balance=999999'))
  await render()

  expect(host.textContent).toContain('真实持仓暂时无法读取')
  expect(host.textContent).not.toContain('secret')
  expect(host.textContent).not.toContain('999999')
})

it('hides previously loaded financial data after an authorization failure', async () => {
  vi.mocked(api.realHoldingsLatest).mockResolvedValueOnce({ accounts: [account] })
  await render()
  expect(host.textContent).toContain('¥100,000.00')

  vi.mocked(api.realHoldingsLatest).mockRejectedValueOnce(Object.assign(new Error('403 secret balance=999999'), { status: 403 }))
  await act(async () => {
    await client.invalidateQueries({ queryKey: ['real-holdings', 'latest'] })
    await vi.advanceTimersByTimeAsync(1)
  })

  expect(api.realHoldingsLatest).toHaveBeenCalledTimes(2)
  expect(host.textContent).toContain('真实持仓暂时无法读取')
  expect(host.textContent).not.toContain('¥100,000.00')
  expect(host.textContent).not.toContain('main')
  expect(host.querySelector('select[aria-label="选择真实持仓账户"]')).toBeNull()
  expect(host.textContent).not.toContain('secret')
  expect(host.textContent).not.toContain('999999')
})
