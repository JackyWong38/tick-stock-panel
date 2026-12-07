// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, ApiError } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { RealHoldingsPage } from './Page'
import type { HoldingsDetail } from './types'

vi.mock('@/lib/api', async importOriginal => ({ ...await importOriginal<typeof import('@/lib/api')>(), api: {
  realHoldingsStatus: vi.fn(), realHoldingsSnapshots: vi.fn(), realHoldingsDetail: vi.fn(),
  saveRealHoldings: vi.fn(), realHoldingsOcr: vi.fn(),
} }))

let host: HTMLElement
let root: Root
let qc: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.mocked(api.realHoldingsStatus).mockResolvedValue({ ocr: { available: true, provider: 'windows_ocr' }, accounts: [], feishu_configured: false })
  vi.mocked(api.realHoldingsSnapshots).mockResolvedValue({ snapshots: [] })
  vi.mocked(api.realHoldingsDetail).mockRejectedValue(new ApiError('暂无快照', 404))
})

afterEach(async () => {
  await act(async () => root.unmount())
  qc.clear()
  host.remove()
  vi.resetAllMocks()
})

async function flush() { await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) }) }

async function render() {
  await act(async () => root.render(<MemoryRouter><QueryClientProvider client={qc}><RealHoldingsPage /></QueryClientProvider></MemoryRouter>))
  await flush()
}

function button(name: string) {
  return Array.from(host.querySelectorAll('button')).find(item => item.textContent === name)!
}

async function selectImage() {
  const input = host.querySelector('input[type="file"]')!
  Object.defineProperty(input, 'files', { configurable: true, value: [new File(['bytes'], '持仓.png', { type: 'image/png' })] })
  await act(async () => input.dispatchEvent(new Event('change', { bubbles: true })))
  await flush()
}

async function selectImages(count: number) {
  const input = host.querySelector('input[type="file"]')!
  Object.defineProperty(input, 'files', { configurable: true, value: Array.from({ length: count }, (_, index) => new File(['bytes'], `持仓${index + 1}.png`, { type: 'image/png' })) })
  await act(async () => input.dispatchEvent(new Event('change', { bubbles: true })))
  await flush()
}

async function fill(label: string, value: string) {
  const field = host.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`)!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(field, value)
    field.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

async function chooseHistoricalDate(value: string) {
  const field = host.querySelector<HTMLInputElement>('input[type="date"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(field, value)
    field.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await flush()
}

const position = { symbol: '999999.SH', name: '合成持仓', quantity: 100, cost_price: null, market_price: 12.25 }

it('keeps OCR results as a draft until the user confirms the complete snapshot', async () => {
  vi.mocked(api.realHoldingsOcr).mockResolvedValue({ text: '999999 100', rows: [position] })
  vi.mocked(api.saveRealHoldings).mockImplementation(async (account, day) => ({
    snapshot: { account_id: account, snapshot_date: day, positions: [position], confirmed_at: day, updated_at: day },
    comparison: { is_baseline: true, prior_date: null, changes: [] },
    review: { strengths: ['已核对记录'], weaknesses: ['缺少上次持仓'], notes: ['净变动不代表实际成交'] },
    notification: { status: 'not_configured' },
  }))
  await render()
  await selectImage()
  expect(host.textContent).toContain('逐行核对')
  expect(button('确认持仓并生成复盘').disabled).toBe(true)
  expect(api.saveRealHoldings).not.toHaveBeenCalled()

  await act(async () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click())
  const invalidate = vi.spyOn(qc, 'invalidateQueries')
  await act(async () => button('确认持仓并生成复盘').click())
  await flush()
  expect(api.saveRealHoldings).toHaveBeenCalledWith('main', expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/), {
    positions: [position], confirmation_note: '', closed_positions: [], account_summary: null,
  })
  expect(host.textContent).toContain('首份持仓基线')
  expect(host.textContent).toContain('当日总盈亏')
  expect(host.textContent).toContain('未提供')
  expect(host.textContent).toContain('飞书机器人未配置')
  expect(invalidate).toHaveBeenCalledWith({ queryKey: QK.realHoldingsLatest })
})

it('shows inferred net share differences and offers explicit same-date editing', async () => {
  const detail: HoldingsDetail = {
    snapshot: { account_id: 'main', snapshot_date: '2026-12-03', positions: [position], confirmed_at: '', updated_at: '' },
    comparison: { is_baseline: false, prior_date: '2026-12-02', changes: [
      { symbol: position.symbol, prior_quantity: 300, current_quantity: 100, quantity_delta: -200 },
    ] },
    review: { strengths: ['已核对记录'], weaknesses: ['需核对减持是否符合计划'], notes: [] },
    notification: { status: 'sent' },
  }
  vi.mocked(api.realHoldingsDetail).mockResolvedValue(detail)
  await render()
  expect(host.textContent).toContain('净减持')
  expect(host.textContent).toContain('-200')
  expect(host.textContent).toContain('飞书已发送')
  expect(host.querySelector('a[aria-label="点评 合成持仓"]')?.getAttribute('href')).toBe('/investment-review?symbol=999999.SH')
  await act(async () => button('修正已确认快照').click())
  expect(host.textContent).toContain('修正仅保存在本地')
  expect(button('确认持仓并生成复盘').disabled).toBe(true)
})

it('keeps unmatched mobile holdings separate and explains inferred quantities', async () => {
  vi.mocked(api.realHoldingsOcr).mockResolvedValue({ layout: 'ths_mobile', text: '', warnings: ['请补填证券代码。'], rows: [
    { symbol: '', name: '样本甲', quantity: 100 },
    { symbol: '', name: '样本乙', quantity: 200 },
  ] })
  await render()
  await selectImage()
  expect(host.textContent).toContain('股数按截图市值除以现价推算')
  expect(host.querySelector<HTMLInputElement>('[aria-label="第 1 行 名称"]')?.value).toBe('样本甲')
  expect(host.querySelector<HTMLInputElement>('[aria-label="第 2 行 名称"]')?.value).toBe('样本乙')
  await act(async () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click())
  await act(async () => button('确认持仓并生成复盘').click())
  expect(api.saveRealHoldings).not.toHaveBeenCalled()
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('证券代码需含')
})

it('keeps zero-share clues unconfirmed and saves only selected daily closes with account P/L', async () => {
  vi.mocked(api.realHoldingsOcr).mockResolvedValue({
    layout: 'ths_mobile', text: '零持仓 123456 654321', rows: [position],
    closed_candidates: [
      { symbol: '123456.SH', name: '合成样例甲' },
      { symbol: '654321.SZ', name: '合成样例乙' },
    ],
    account_summary: { equity: 111111.11, daily_pnl: -321.45, daily_return_pct: -0.28 },
  })
  vi.mocked(api.saveRealHoldings).mockImplementation(async (account, day, body) => ({
    snapshot: {
      account_id: account, snapshot_date: day, positions: body.positions,
      closed_positions: body.closed_positions, account_summary: { ...body.account_summary!, return_source: 'broker' },
      confirmed_at: day, updated_at: day,
    },
    comparison: { is_baseline: true, prior_date: null, changes: [] },
    review: { strengths: ['已核对记录'], weaknesses: [], notes: [] },
    notification: { status: 'not_configured' },
  }))
  await render()
  await selectImage()
  expect(host.textContent).toContain('零持仓只作当日卖出线索，不会自动确认')
  expect(host.querySelector<HTMLInputElement>('[aria-label="确认第 1 条为当日已卖出"]')?.checked).toBe(false)
  expect(host.querySelector<HTMLInputElement>('[aria-label="确认第 2 条为当日已卖出"]')?.checked).toBe(false)
  expect(host.querySelector<HTMLInputElement>('[aria-label="当日盈亏比例（%，如 -0.3）"]')?.value).toBe('-0.28')
  expect(api.saveRealHoldings).not.toHaveBeenCalled()

  await act(async () => host.querySelector<HTMLInputElement>('[aria-label="确认第 1 条为当日已卖出"]')!.click())
  await act(async () => Array.from(host.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')).at(-1)!.click())
  await act(async () => button('确认持仓并生成复盘').click())
  await flush()

  expect(api.saveRealHoldings).toHaveBeenCalledWith('main', expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/), {
    positions: [position], confirmation_note: '',
    closed_positions: [{ symbol: '123456.SH', name: '合成样例甲', daily_pnl: null, daily_return_pct: null }],
    account_summary: {
      equity: 111111.11, market_value: null, position_pct: null, floating_pnl: null,
      available_cash: null, withdrawable_cash: null, daily_pnl: -321.45, daily_return_pct: -0.28,
    },
  })
  expect(host.textContent).toContain('−¥321.45')
  expect(host.textContent).toContain('−0.28%')
  expect(host.textContent).toContain('券商显示')
  expect(host.textContent).toContain('当日已确认卖出')
  expect(host.textContent).toContain('不含准确卖出股数、成交价或成交时间')
})

it('leaves an estimated return editable so a saved daily ratio is recalculated', async () => {
  vi.mocked(api.realHoldingsDetail).mockResolvedValue({
    snapshot: {
      account_id: 'main', snapshot_date: '2026-12-03', positions: [position],
      account_summary: { equity: 1000, daily_pnl: 10, daily_return_pct: 0.99, return_source: 'estimated' },
      confirmed_at: '', updated_at: '',
    },
    comparison: { is_baseline: true, prior_date: null, changes: [] },
    review: { strengths: [], weaknesses: [], notes: [] }, notification: { status: 'not_configured' },
  })
  await render()
  await act(async () => button('修正已确认快照').click())
  expect(host.querySelector<HTMLInputElement>('[aria-label="当日盈亏比例（%，如 -0.3）"]')?.value).toBe('')
  expect(host.textContent).toContain('估算的比例或持仓市值会留空')
})

it('merges multiple OCR summaries without replacing manual values and leaves conflicts blank', async () => {
  vi.mocked(api.realHoldingsOcr)
    .mockResolvedValueOnce({ text: '截图一', rows: [], account_summary: {
      equity: 10000, market_value: 8000, position_pct: 80, floating_pnl: -25,
      available_cash: 2000, withdrawable_cash: 1500, daily_pnl: 12, daily_return_pct: 0.12,
    } })
    .mockResolvedValueOnce({ text: '截图二', rows: [], account_summary: {
      equity: 12000, market_value: 8000, position_pct: 80, floating_pnl: -25,
      available_cash: 1800, withdrawable_cash: 1500, daily_pnl: 16, daily_return_pct: 0.12,
    } })
  await render()
  await act(async () => button('手动录入').click())
  await fill('账户总资产（元）', '12345')
  await fill('浮动盈亏（元）', '0')
  await selectImages(2)

  expect(host.querySelector<HTMLInputElement>('[aria-label="账户总资产（元）"]')?.value).toBe('12345')
  expect(host.querySelector<HTMLInputElement>('[aria-label="总持仓市值（元）"]')?.value).toBe('8000')
  expect(host.querySelector<HTMLInputElement>('[aria-label="仓位（%，可高于 100）"]')?.value).toBe('80')
  expect(host.querySelector<HTMLInputElement>('[aria-label="浮动盈亏（元）"]')?.value).toBe('0')
  expect(host.querySelector<HTMLInputElement>('[aria-label="可用资金（元）"]')?.value).toBe('')
  expect(host.querySelector<HTMLInputElement>('[aria-label="当日总盈亏（元）"]')?.value).toBe('')
  expect(host.querySelector('[role="status"]')?.textContent).toContain('账户汇总数值不一致')
})

it('saves negative or zero floating P/L and preserves a broker position percentage above 100', async () => {
  vi.mocked(api.realHoldingsOcr).mockResolvedValue({ text: '账户概要', rows: [], account_summary: {
    equity: 100000, market_value: 125000, position_pct: 125.5, floating_pnl: -12,
    available_cash: 0, withdrawable_cash: 0, daily_pnl: 0, daily_return_pct: 0,
  } })
  vi.mocked(api.saveRealHoldings).mockImplementation(async (account, day, body) => ({
    snapshot: {
      account_id: account, snapshot_date: day, positions: body.positions,
      account_summary: { ...body.account_summary!, return_source: 'broker', position_source: 'broker', market_value_source: 'broker' },
      confirmed_at: day, updated_at: day,
    },
    comparison: { is_baseline: true, prior_date: null, changes: [] },
    review: { strengths: [], weaknesses: [], notes: [] }, notification: { status: 'not_configured' },
  }))
  await render()
  await selectImage()
  await act(async () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click())
  await act(async () => button('确认持仓并生成复盘').click())
  await flush()

  expect(api.saveRealHoldings).toHaveBeenCalledWith('main', expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/), {
    positions: [], confirmation_note: '', closed_positions: [],
    account_summary: {
      equity: 100000, market_value: 125000, position_pct: 125.5, floating_pnl: -12,
      available_cash: 0, withdrawable_cash: 0, daily_pnl: 0, daily_return_pct: 0,
    },
  })
  expect(host.textContent).toContain('125.50%')
  expect(host.textContent).toContain('−¥12.00')
  expect(host.textContent).toContain('¥0.00')
})

it('clears saved derived summary values for recalculation while retaining broker values and historical date', async () => {
  vi.mocked(api.realHoldingsDetail).mockResolvedValue({
    snapshot: {
      account_id: 'main', snapshot_date: '2026-12-03', positions: [position],
      account_summary: {
        equity: 100000, market_value: 1225, position_pct: 1.225, floating_pnl: -50,
        available_cash: 3000, withdrawable_cash: 2500, daily_pnl: 0, daily_return_pct: 0.25,
        return_source: 'estimated', position_source: 'derived', market_value_source: 'positions',
      },
      confirmed_at: '', updated_at: '',
    },
    comparison: { is_baseline: true, prior_date: null, changes: [] },
    review: { strengths: [], weaknesses: [], notes: [] }, notification: { status: 'not_configured' },
  })
  vi.mocked(api.saveRealHoldings).mockImplementation(async (account, day, body) => ({
    snapshot: { account_id: account, snapshot_date: day, positions: body.positions, account_summary: body.account_summary, confirmed_at: day, updated_at: day },
    comparison: { is_baseline: true, prior_date: null, changes: [] },
    review: { strengths: [], weaknesses: [], notes: [] }, notification: { status: 'not_configured' },
  }))
  await render()
  await chooseHistoricalDate('2026-12-03')
  expect(host.textContent).toContain('2026-12-03')
  expect(host.textContent).toContain('¥1,225.00')
  expect(host.textContent).toContain('按持仓现价汇总')
  await act(async () => button('修正已确认快照').click())
  expect(host.querySelector<HTMLInputElement>('[aria-label="总持仓市值（元）"]')?.value).toBe('')
  expect(host.querySelector<HTMLInputElement>('[aria-label="仓位（%，可高于 100）"]')?.value).toBe('')
  expect(host.querySelector<HTMLInputElement>('[aria-label="当日盈亏比例（%，如 -0.3）"]')?.value).toBe('')
  expect(host.querySelector<HTMLInputElement>('[aria-label="浮动盈亏（元）"]')?.value).toBe('-50')
  await act(async () => Array.from(host.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')).at(-1)!.click())
  await act(async () => button('确认持仓并生成复盘').click())
  await flush()
  expect(api.saveRealHoldings).toHaveBeenCalledWith('main', '2026-12-03', expect.objectContaining({
    account_summary: expect.objectContaining({
      equity: 100000, market_value: null, position_pct: null, floating_pnl: -50,
      available_cash: 3000, withdrawable_cash: 2500, daily_pnl: 0, daily_return_pct: null,
    }),
  }))
})

it('rejects negative asset amounts and negative position percentage before saving', async () => {
  await render()
  await act(async () => button('手动录入').click())
  await fill('账户总资产（元）', '100')
  await fill('总持仓市值（元）', '-1')
  await act(async () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click())
  await act(async () => button('确认持仓并生成复盘').click())
  expect(api.saveRealHoldings).not.toHaveBeenCalled()
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('不能小于 0')
  await fill('总持仓市值（元）', '0')
  await fill('仓位（%，可高于 100）', '-0.1')
  await act(async () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click())
  await act(async () => button('确认持仓并生成复盘').click())
  expect(api.saveRealHoldings).not.toHaveBeenCalled()
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('不能小于 0')
})
