// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, ApiError } from '@/lib/api'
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
  await act(async () => button('确认持仓并生成复盘').click())
  await flush()
  expect(api.saveRealHoldings).toHaveBeenCalledWith('main', expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/), {
    positions: [position], confirmation_note: '', closed_positions: [], account_summary: null,
  })
  expect(host.textContent).toContain('首份持仓基线')
  expect(host.textContent).toContain('当日总盈亏')
  expect(host.textContent).toContain('未提供')
  expect(host.textContent).toContain('飞书机器人未配置')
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
    account_summary: { equity: 111111.11, daily_pnl: -321.45, daily_return_pct: -0.28 },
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
  expect(host.textContent).toContain('编辑总资产或当日盈亏后会重新计算')
})
